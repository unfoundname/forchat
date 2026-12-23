"""Resolve check inputs without executing the check."""
from __future__ import annotations

import json
import math
from collections import Counter
from hashlib import sha256
from pathlib import Path

from .atomic_file import native_child, native_path, open_resolved_file, ordinary_project_file
from .check_evidence import (
    DEFAULT_CHECK_TIMEOUT,
    check_key,
    check_scope_arguments,
    relative_check_path,
)
from .node_check_entries import (
    NODE_CHECK_HINT,
    NODE_CHECK_SUFFIXES,
    discover_tests,
    interpreter_request,
    package_baselines,
    package_request,
    private_runner_inputs,
    project_script,
    suite_inputs,
)
from .secrets_runtime import redact_secrets
from .workspace_scan import nearby_files

CHECK_SUFFIXES = NODE_CHECK_SUFFIXES | {".py"}


def valid_check_timeout(value):
    try:
        return type(value) in (int, float) and value > 0 and math.isfinite(value)
    except OverflowError:
        return False


def unavailable_files(root, paths):
    problems = []
    for name in dict.fromkeys(paths):
        try:
            path = native_child(root, name) if relative_check_path(name) else None
            if path and path.is_file():
                with path.open("rb") as source:
                    source.read(1)
                continue
            issue = "目录，请列出具体文件" if path and path.is_dir() else "缺失或路径无效"
            if path and not path.exists() and (choices := nearby_files(root, name)):
                issue += "，同目录相近名称 " + redact_secrets("、".join(choices))[:240]
        except (OSError, ValueError, RuntimeError):
            issue = "不可读"
        problems.append(f"{redact_secrets(name)[:240]}（{issue}）")
        if len(problems) >= 6:
            break
    return "。待核对：" + "、".join(problems) if problems else ""


def check_entry_allowed(target, args):
    if "node_modules" in target.parts and ".evidence" in target.parts:
        return private_runner_inputs(target, args) is not None
    if target.suffix in CHECK_SUFFIXES:
        return True
    inputs = suite_inputs(args)
    return inputs is not None and (target.name == "package.json" or bool(
        inputs and args[0] == "tsc" and target.name == Path(inputs[0]).name))


def input_runner(target, work, args):
    """Vitest and tsc can be launched from their actual source/config, without a package script."""
    inputs = suite_inputs(args)
    return bool(inputs and args[0] in ("vitest", "tsc", "node") and target == work / inputs[0])


def prepare_check_scope(scope, tree, *, targets=None, local=False, checkout=None):
    """Resolve runner aliases and freeze their concrete inputs before the first check."""
    if not isinstance(scope, dict) or not isinstance(scope.get("checks"), list):
        return scope
    references = scope.get("baseline_files", [])
    if not isinstance(references, list) or not all(relative_check_path(p) for p in references):
        return scope
    bound, checks, errors = list(references), [], []
    for index, item in enumerate(scope["checks"], 1):
        if isinstance(item, dict) and isinstance(item.get("cwd"), str):
            directory = Path(item["cwd"])
            if (local and checkout and not directory.is_absolute() and ".." not in directory.parts
                    and directory.is_relative_to(checkout)):
                directory = directory.relative_to(checkout)
                item = {**item, "cwd": directory.as_posix()}
            if directory.is_absolute() or ".." in directory.parts:
                if (not directory.is_relative_to(tree) or directory.resolve() != directory
                        or ".worktrees" in directory.relative_to(tree).parts):
                    raise ValueError(f"第 {index} 项 cwd 必须在本工作树内。省略 cwd 使用当前树，整合根检查由上级执行")
                item = {**item,"cwd":directory.relative_to(tree).as_posix()}
        key = check_key(item)
        if not key:
            return scope
        script, cwd, args = key
        work = tree / cwd
        if not work.resolve().is_relative_to(tree) or ".worktrees" in Path(cwd).parts:
            checks.append(item)
            continue
        manifest = (Path(cwd) / "package.json").as_posix()
        try:
            if request := interpreter_request(script, args, local_work=work if local else None):
                script, args = request
                if Path(script).suffix or "node_modules" in Path(script).parts:
                    script = (Path(cwd) / script).as_posix()
                item = {**item, "script": script, "args": args}
            entry = "package.json" if script == manifest else script
            if (private := private_runner_inputs(entry, args)) is not None:
                bound.extend((Path(cwd) / p).as_posix() for p in private)
            argv = (list(args) if input_runner(tree / script, work, list(args))
                    else package_request(entry, list(args), work))
            if argv is not None:
                inputs = suite_inputs(argv)
                if inputs is None:
                    raise ValueError(NODE_CHECK_HINT)
                anchor = manifest
                if argv[0] in ("vitest", "tsc", "node") and (local or not (tree / manifest).is_file()
                                                          or input_runner(tree / script, work, argv)):
                    if not inputs and argv[0] == "vitest":
                        inputs = discover_tests(work)
                        argv = [*argv, *inputs]
                    if inputs:
                        anchor = (Path(cwd) / inputs[0]).as_posix()
                item = {**item, "script": anchor, "args": argv}
                bound.extend((Path(cwd) / p).as_posix() for p in inputs)
                bound.extend(package_baselines(tree, work, argv))
            elif cwd != "." and not (tree / script).is_file() and (work / script).is_file():
                item = {**item, "script": (Path(cwd) / script).as_posix()}
            if targets is not None:
                if not check_entry_allowed(Path(item["script"]), item.get("args")):
                    raise ValueError("检查需要项目脚本和可断言的退出码。查询命令可由检查脚本调用。")
                if Path(item["script"]).parts[:1] == ("artifacts",) and not (tree/item["script"]).is_file():
                    raise ValueError("运行附件不在项目内，不能作为项目检查脚本。")
        except (OSError, ValueError) as exc:
            message = f"第 {index} 项 {item.get('name') or script}（{script}），{exc}"
            if targets is None:
                raise ValueError(message) from exc
            errors.append(message)
            continue
        checks.append(item)
    if errors:
        if not checks or not check_scope_problem({**scope, "checks":checks}):
            try:
                require_target_coverage(checks, {c["name"] for c in targets},
                                        {c["name"] for c in targets if "required_image" not in c}, grouped=True)
            except ValueError as exc:
                errors.append(str(exc))
        raise ValueError("\n".join(errors))
    result = {**scope, "checks": checks}
    if bound:
        result["baseline_files"] = list(dict.fromkeys(bound))
    return result


def grouped_scope(scope, *, named_goals=False):
    """Fold compatible invocations. Resolved partial scopes also have named goals."""
    grouped = {}
    for item in scope["checks"]:
        key = check_key(item)
        if key not in grouped:
            grouped[key] = item
            continue
        original = grouped[key]
        if (original.get("timeout_seconds") != item.get("timeout_seconds")
                or original.get("parallel", False) != item.get("parallel", False)):
            if named_goals:
                raise ValueError("分批预检的同一入口使用了不同超时或并发设置，请统一后整组提交。")
            return scope
        if not named_goals and (not original.get("covers") or not item.get("covers")):
            return scope
        goals: list[str] = []
        for part in (original, item):
            goals.extend(part.get("covers") or [part.get("name") or part["script"]])
        grouped[key] = {**original, "covers": list(dict.fromkeys(goals))}
    return {**scope, "checks":list(grouped.values())}


def require_target_coverage(checks, names, required, *, grouped):
    if not grouped and any("covers" in c for c in checks):
        raise ValueError("仅需求驱动的整合验收可用 covers 声明一套检查覆盖多个目标")
    labels = [c.get("name") or c["script"] for c in checks]
    bound = [name for c, label in zip(checks, labels) for name in c.get("covers", [label])]
    if any(not isinstance(name, str) for name in (*labels, *bound)):
        raise ValueError("检查名称必须是验收项原名")
    # Different checks may verify the same requirement. Each declared check
    # still runs and contributes a distinct result to the frozen receipt.
    covered = set(bound)
    problems = []
    for title, keys in (("缺少", required - covered), ("未声明", covered - names),
                        ("检查名重复", {key for key, count in Counter(labels).items() if count > 1})):
        if keys:
            problems.append(title + " " + "、".join(sorted(keys)))
    if problems:
        hint = "不同检查可用不同的 name 和 covers 共同验证同一目标。" if grouped else ""
        raise ValueError("同名检查须逐项覆盖非图像目标。" + "。".join(problems)[:1800] + "。" + hint
                         + "截图项另用 browser 实测。")


def check_scope_problem(scope) -> str | None:
    if not isinstance(scope, dict) or set(scope) - {"checks", "candidate_files", "baseline_files", "timeout_seconds"}:
        return "check_scope 只接受 checks、candidate_files、baseline_files 和 timeout_seconds"
    if not valid_check_timeout(scope.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)):
        return "check_scope.timeout_seconds 必须为有限的正数"
    checks = scope.get("checks")
    if (not isinstance(checks, list) or not checks or any(
        not isinstance(item, dict) or set(item) - {"script", "cwd", "args", "name", "covers", "parallel","timeout_seconds","on_merge"}
        or type(item.get("parallel", False)) is not bool
        or check_key(item) is None or not check_entry_allowed(Path(item["script"]), item.get("args"))
        for item in checks
    )):
        return ('check_scope.checks 必须列出项目内的 Python、JavaScript 或 TypeScript 测试文件与参数，例如 '
                '[{"script":"checks/verify.py","args":["backend"]}]。' + NODE_CHECK_HINT)
    for item in checks:
        if "on_merge" in item and item["on_merge"] is not False:
            paths = item["on_merge"]
            if (not isinstance(paths, list) or len(paths)>64 or any(
                    not relative_check_path(p) or not Path(p).parts or any(c in p for c in "*?:\x00")
                    or set(s.casefold() for s in Path(p).parts) & {".git",".worktrees",".evidence",".screenshots","node_modules"}
                    for p in paths)):
                return "on_merge 只列整合时需要的项目文件相对路径，不能越出工作树。"
        if "timeout_seconds" in item and not valid_check_timeout(item["timeout_seconds"]):
            return "每项检查的 timeout_seconds 必须为有限的正数"
        if "covers" in item:
            names = item["covers"]
            if (not isinstance(names, list) or not names or any(not isinstance(n, str) or not n.strip() for n in names)
                    or len(set(names)) != len(names)):
                return "检查 covers 须为非空、互不重复的验收项名称数组"
    for field in ("candidate_files", "baseline_files"):
        paths = scope.get(field, [])
        if (not isinstance(paths, list) or field == "candidate_files" and not paths
                or any(not relative_check_path(path) or Path(path).as_posix() == "."
                       or "*" in path or "?" in path for path in paths)):
            return f"check_scope.{field} 必须为具体的工作区相对文件路径数组，candidate_files 不可为空"
    return None


def read_check_scope_input(root: Path, path: str, key: str, *, expected_sha256: str | None = None) -> tuple[dict, str]:
    if not relative_check_path(path):
        raise ValueError(f"{path} 超出共享工作区")
    relative = Path(path)
    try:
        with open_resolved_file(lambda: ordinary_project_file(root, relative)) as (_, stream, _):
            payload = stream.read()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"无法读取普通验收声明文件 {path}") from exc
    fingerprint = sha256(payload).hexdigest()
    if expected_sha256 is not None and fingerprint != expected_sha256:
        raise ValueError(f"验收声明文件 {path} 已变化，SHA-256 不匹配")
    try:
        document = json.loads(payload.decode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"验收声明文件 {path} 必须是有效的 UTF-8 JSON") from exc
    scope = document.get(key) if isinstance(document, dict) else None
    if scope is None:
        raise ValueError(f"{path} 缺少 {key}")
    if problem := check_scope_problem(scope):
        raise ValueError(problem)
    return check_scope_arguments(scope), fingerprint


def resolve_check(root: Path, item: dict, trusted_root: Path | None = None):
    try:
        target = (root / str(item.get("script") or "")).resolve()
        work = (root / str(item.get("cwd") or "")).resolve()
        if not (target.is_relative_to(root) or trusted_root and target.is_relative_to(trusted_root)):
            return target, work, [], "脚本越界"
        if (not check_entry_allowed(target, item.get("args")) or not Path(native_path(target)).is_file()
                or target.suffix != ".py" and not target.is_relative_to(root)):
            return target, work, [], "脚本不存在或不是工作区内的 Python、JavaScript、TypeScript 检查入口"
        if not work.is_relative_to(root):
            return target, work, [], "cwd 越界"
        if not Path(native_path(work)).is_dir():
            return target, work, [], "cwd 不存在或不是目录"
        direct = input_runner(target, work, item.get("args"))
        private = private_runner_inputs(target, item.get("args"))
        if private is not None and (not target.is_relative_to(work)
                                    or target != root / item["script"]):
            return target, work, [], "本地检查入口不能经过目录链接"
        if target.suffix == ".json" and target.name != "package.json" and not direct:
            return target, work, [], "类型检查应绑定实际使用的配置文件"
        if target.name == "package.json" or direct or private is not None:
            if target.name == "package.json" and target.parent != work:
                return target, work, [], "包测试的 cwd 必须是该 package.json 所在的目录"
            command = item["args"]
            if command[0] in ("npm", "pnpm") and not project_script(work, command[2]):
                return target, work, [], f"本包没有声明 scripts.{command[2]}"
            for value in private if private is not None else suite_inputs(item.get("args")):
                source = (work / value).resolve()
                if not source.is_relative_to(work) or source != work / value or not Path(native_path(source)).is_file():
                    return target, work, [], f"测试输入须为包内的具体文件：{value}"
        args = item.get("args")
        if args is not None and not isinstance(args, list):
            return target, work, [], "args 必须是数组"
        return target, work, args or [], None
    except (OSError, RuntimeError, ValueError):
        return root, root, [], "无法解析检查脚本或工作目录"
