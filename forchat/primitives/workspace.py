"""Generic run workspace and per-worker workspace lifecycle."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..atomic_file import native_child, native_path, read_regular_file
from ..check_evidence import file_fingerprints, relative_check_path
from ..secrets_runtime import redact_secrets
from ..workspace_scan import MAX_BYTES
from .check_receipt import handoff_receipt_current


def worker_root(worker: Any, workspace: Any = None) -> Path:
    """Resolve paths against the execution's bound root, including reused worktrees."""
    return Path(getattr(worker, "workspace_path", None) or
                getattr(workspace, "root", None) or Path.cwd()).resolve()


def worker_workspace(runtime, worker) -> Path | None:
    bound = getattr(worker, "workspace_path", "")
    if bound:
        return Path(bound).resolve()
    workspace = getattr(runtime, "workspace", None)
    if workspace is None:
        return None  # No directory isolation: conservatively shared.
    root = Path(workspace.root)
    if getattr(runtime, "shared_workspace", False):
        return root.resolve()
    known = getattr(workspace, "workers", {}).get(worker.id)
    return Path(known or root / "workers" / worker.id).resolve()


def effective_scope(granted, template_scope, parent_scope) -> list[str]:
    return list(granted if granted is not None else template_scope or parent_scope)


def scope_grant_problem(root: Path, paths: object, parent_scope: list[str]) -> str | None:
    if not isinstance(paths, list) or any(
        not isinstance(path, str) or not path.strip() or "\x00" in path for path in paths
    ):
        return "paths 必须是有效的工作区路径数组"
    if not paths:
        return None
    try:
        parents = [(root / path).resolve() for path in parent_scope] or [root]
        targets = [(root / path).resolve() for path in paths]
    except (OSError, RuntimeError, ValueError):
        return "无法解析 paths 或父级的授权范围"
    for path, target in zip(paths, targets):
        if not target.is_relative_to(root) or not any(target.is_relative_to(parent) for parent in parents):
            return f"不能把 {path} 授权给子 worker，超出当前范围 {parent_scope or ['项目根']}"
    return None


def pinned_file(spec) -> tuple[str, str]:
    if isinstance(spec, dict):
        path, digest = spec.get("path"), spec.get("sha256")
        if (set(spec) == {"path", "sha256"} and isinstance(path, str) and path.strip()
                and isinstance(digest, str) and len(digest) == 64
                and all(char in "0123456789abcdefABCDEF" for char in digest)):
            return path, digest.lower()
    raise ValueError("版本锁定输入需要 path 和 64 位 sha256")


def load_pinned_json(root: Path, spec, guard, scope):
    """Decode the exact checked bytes of an authorized workspace input."""
    path, digest = pinned_file(spec)
    if not relative_check_path(path):
        raise ValueError("计划使用工作区相对文件路径")
    target = native_child(root, path)
    if target is None or not target.is_file():
        raise ValueError(f"计划文件不可读或越界：{path}")
    if guard and (problem := guard("read", json.dumps({"path": path}), scope)):
        raise ValueError(problem)
    with target.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("计划文件超过可读取的大小上限")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("计划 sha256 与交接不一致")
    try:
        value = json.loads(raw.decode("utf-8-sig"))
    except ValueError as exc:
        raise ValueError("计划文件必须是 UTF-8 JSON") from exc
    return value, path, digest


def check_declared_paths(workspace: Path | None, paths: object, guard, scope, *,
                         write_tools: tuple[str, ...] | None = None, parent_scope=(),
                         confirmed: dict | None = None, commands=(), command_available=False) -> tuple[str, str] | None:
    output = write_tools is not None
    field = "required_outputs" if output else "required_inputs"
    if not isinstance(paths, list):
        return "", f"{field} 必须是数组"
    entries: list[tuple[str, str | None]] = []
    for item in paths:
        path, digest = item, None
        if not output and isinstance(item, dict):
            try:
                path, digest = pinned_file(item)
            except ValueError as exc:
                return str(item.get("path") or ""), str(exc)
        if not isinstance(path, str) or not path.strip():
            return "", f"{field} 必须是工作区相对文件路径"
        entries.append((path, digest))
    if paths and workspace is None:
        return "", f"{field} 需要已绑定的共享工作区才能在派发前核对"
    if workspace is None:
        return None
    for path, digest in dict.fromkeys(entries):
        relative = Path(path)
        if relative.anchor:
            return path, "需要工作区相对路径"
        try:
            target = native_child(workspace, relative)
            if target is None:
                return path, "路径越出工作区"
            arguments = json.dumps({"path": path}, ensure_ascii=False)
            if output:
                declared = Path(os.path.normpath(relative))
                linked = [command for command in commands if any(declared == Path(item) for item in command.outputs)]
                if linked:
                    if not command_available:
                        return path, "声明的 bash 写入工具不可用"
                    # An eligible command must be able to write all of its outputs.
                    for command in linked:
                        blocked = command_output_problem(workspace, command, guard, scope, parent_scope)
                        if blocked is None:
                            break
                    else:
                        return blocked
                elif problem := _output_problem(workspace, target, guard, arguments, scope, parent_scope, write_tools):
                    return path, problem
            elif guard and (problem := guard("read", arguments, scope)):
                return path, problem
            elif not target.is_file():
                return path, "输入文件不存在或不是文件"
            elif digest is not None:
                current = file_fingerprints(workspace, [path])
                if current is None or current[path] != digest:
                    return path, "输入 sha256 与交接不一致，请取得当前候选的回执"
            else:
                with target.open("rb"):
                    pass
            if confirmed is not None:
                record = confirmed.setdefault(relative.as_posix(), {})
                if digest is not None:
                    record["sha256_at_dispatch"] = digest
        except (OSError, RuntimeError, ValueError):
            return path, "无法核对输出写入条件" if output else "无法读取输入文件"
    return None


def dispatch_readings(root, paths, guard, parent_scope, child_scope):
    """Freeze a small reading packet, checking both sides before disclosing any contents."""
    if not isinstance(paths, list) or any(not isinstance(p, str) or not relative_check_path(p) for p in paths):
        raise ValueError("required_reads 须为工作区相对路径数组")
    packet = {}
    remaining = 32_768
    for name in dict.fromkeys(paths):
        for scope in (parent_scope, child_scope):
            if problem := check_declared_paths(root, [name], guard, scope):
                raise ValueError(f"{name}：{problem[1]}")
        path = Path(native_path(root / name))
        if path.resolve() != path.absolute():
            raise ValueError(f"必读文件路径不能经过链接：{name}")
        raw = read_regular_file(path, remaining)
        if raw is None:
            raise ValueError(f"必读材料 {name} 无法放入剩余 {remaining} 字节；"
                             "要求普通文件，合计 32 KiB。请传短索引，其他材料作为带哈希的 required_inputs。")
        packet[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "text": redact_secrets(raw.decode("utf-8-sig"))}
        remaining -= len(raw)
    return packet


def dispatch_start_problem(worker, root: Path, guard, log, *, resumed=False,
                           require_receipt=False) -> tuple[str, str] | None:
    preflight = worker.dispatch_preflight or {}
    receipt = preflight.get("check_receipt_state")
    pinned = {
        path: digest
        for path, reference in preflight.get("inputs", {}).items()
        if (digest := reference.get("sha256_at_dispatch"))
    }
    first_start = bool(pinned or receipt)
    # A resume can create a new delivery even when the original never started.
    if first_start and (resumed or worker.delivery != 1):
        first_start = not any(
            event.get("type") == "worker_started" and event.get("worker_id") == worker.id
            for event in log.iter_events()
        )
    if (require_receipt or (first_start and receipt)) and not handoff_receipt_current(
        root, receipt, expected_baseline=preflight.get("check_scope_baseline"),
    ):
        return "check_handoff_invalidated", "开工时验收回执已失效，需要上游按当前候选重新验收。"
    if not first_start:
        return None
    verified = (receipt or {}).get("candidate_files", {})
    pins = [{"path": path, "sha256": digest} for path, digest in pinned.items() if verified.get(path) != digest]
    if not pins:
        return None
    problem: tuple[str, str] | None
    if str(root) != preflight.get("workspace"):
        problem = pins[0]["path"], "当前工作区与派发时不一致"
    else:
        problem = check_declared_paths(root, pins, guard, worker.scope)
    if problem:
        path, detail = problem
        return "input_handoff_invalidated", f"开工时无法核对锁定输入 {path}。{detail}。"
    return None


def delivery_outputs(worker) -> list[str]:
    preflight = worker.dispatch_preflight or {}
    if worker.delivery == 1 or preflight.get("require_output_changes"):
        return preflight.get("outputs", [])
    return []


def delivery_output_fields(worker) -> dict:
    outputs = delivery_outputs(worker)
    return {"required_outputs": outputs} if outputs else {}


def _output_baseline(root: Path, outputs: list[str]) -> dict[str, str | None] | None:
    baseline: dict[str, str | None] = {}
    for path in outputs:
        try:
            target = native_child(root, path)
            if target is None:
                return None
            try:
                target.stat()
            except FileNotFoundError:
                baseline[path] = None
                continue
            current = file_fingerprints(root, [path])
        except (OSError, RuntimeError, ValueError):
            return None
        if current is None:
            return None
        baseline[path] = current[path]
    return baseline


def start_output_baseline(worker, workspace) -> dict:
    preflight = worker.dispatch_preflight or {}
    if not preflight.get("require_output_changes"):
        return {}
    if preflight.get("output_baseline_delivery") != worker.delivery:
        root = worker_root(worker, workspace)
        baseline = _output_baseline(root, delivery_outputs(worker)) if str(root) == preflight["workspace"] else None
        worker.dispatch_preflight = {
            **preflight,
            "output_baseline": baseline,
            "output_baseline_delivery": worker.delivery,
        }
    return {"output_baseline": worker.dispatch_preflight["output_baseline"]}


def command_output_problem(workspace, command, guard, scope, parent_scope=(), *,
                           allow_directory=False) -> tuple[str, str] | None:
    if not command.outputs:
        return None
    args = {"command": list(command.argv)}
    if guard and (problem := guard("bash", json.dumps(args, ensure_ascii=False), scope)):
        return command.outputs[0], problem
    for path in command.outputs:
        try:
            target = native_child(workspace, path)
            if target is None:
                return path, "路径越出工作区"
            arguments = json.dumps({**args, "path": path}, ensure_ascii=False)
            if problem := _output_problem(workspace, target, guard, arguments, scope, parent_scope,
                                          ("bash",), allow_directory=allow_directory):
                return path, problem
        except (OSError, RuntimeError, ValueError):
            return path, "无法核对输出写入条件"
    return None


def _output_problem(workspace, target, guard, arguments, scope, parent_scope, write_tools, *,
                    allow_directory=False) -> str | None:
    for allowed in (scope, parent_scope):
        if allowed and not any((base := native_child(workspace, part)) is not None
                               and target.is_relative_to(base) for part in allowed):
            return f"输出不在可写授权范围 {list(allowed)}"
    directory = allow_directory and target.is_dir() and target.resolve() == target
    if target.exists() and not (target.is_file() or directory):
        return "输出路径必须是普通文件或可核验的命令输出目录" if allow_directory else "输出路径已存在且不是普通文件"
    tool = next((name for name in write_tools if name != "edit_file" or target.is_file()), None)
    if not tool:
        return "模板缺少适用于该文件的 write_file/edit_file 工具"
    if guard and (problem := guard(tool, arguments, scope)):
        return problem
    existing_parent = next(parent for parent in target.parents if parent.exists())
    if not existing_parent.is_dir() or not os.access(existing_parent, os.W_OK):
        return "输出目录不可写"
    if target.is_file() and not os.access(target, os.W_OK):
        return "输出文件不可写"
    return None


@dataclass
class RunWorkspace:
    """A temporary workspace owned by one run.

    The core only manages paths and cleanup; creating a git worktree or copying
    project files is a tool/workflow policy.
    """

    root: Path
    workers: dict[str, Path] = field(default_factory=dict)
    _owns_root: bool = False
    private_workers_root: Path | None = None

    @classmethod
    def create(cls, base: Path | str, run_id: str) -> "RunWorkspace":
        root = Path(base) / run_id
        root.mkdir(parents=True, exist_ok=True)
        return cls(root=root, _owns_root=True)

    @classmethod
    def at(cls, path: Path | str) -> "RunWorkspace":
        root = Path(path)
        root.mkdir(parents=True, exist_ok=True)
        return cls(root=root, _owns_root=True)

    @classmethod
    def temporary(cls, prefix: str = "forchat-run-") -> "RunWorkspace":
        return cls(root=Path(tempfile.mkdtemp(prefix=prefix)), _owns_root=True)

    def worker_dir(self, worker_id: str) -> Path:
        if not worker_id or "/" in worker_id or "\\" in worker_id or ".." in worker_id:
            raise ValueError("worker_id contains unsafe characters")
        path = (self.private_workers_root or self.root / "workers") / worker_id
        path.mkdir(parents=True, exist_ok=True)
        self.workers[worker_id] = path
        return path

    def cleanup(self) -> None:
        if self._owns_root:
            shutil.rmtree(self.root, ignore_errors=True)
        self.workers.clear()
