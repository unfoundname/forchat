"""Policy：执行前的确定性护栏。

**它不是沙箱。** 沙箱靠容器 / cgroup / 只读挂载 / 独立用户，属于部署层；
这里只做参数级检查，挡的是"模型主动声明越界路径"，挡不了 shell 命令内部自己去越界。

白名单式：只有 `READONLY_TOOLS` 里的工具按"只读"处理；其余工具**默认受限**，
其参数里的路径必须落在项目根（以及 worker 的 scope）内。新工具忘了登记也不会自动放行——
它要么没有路径参数（不受影响），要么就按受限工具检查。

它拦这些：
- 路径跑出项目根（`../` 逃逸、绝对路径指向别处、`..\\ForChat-evil` 前缀绕过）
- 路径跑出 worker 的授权范围（scope）
- 敏感文件（.env、.git、私钥、证书）
- git 参数里出现的越界路径
- run_checks 里每个 check 的 script/cwd
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from forchat import registry

from .check_specs import check_entry_allowed
from .git_args import git_arguments
from .workflows.dispatch_paths import checkpoint_map
from .workspace_scan import DENY_PARTS as DENY_PARTS
from .workspace_scan import DENY_SUFFIXES as DENY_SUFFIXES
from .workspace_scan import protected_path_problem

READONLY_TOOLS = {
    "read", "grep", "glob",
    "read_state", "read_worker_report", "read_facts", "read_contracts", "inspect_worker",
    "web_fetch", "web_search", "screenshot", "window_screenshot", "page_screenshot",
    "page_text", "read_image", "image_diff", "image_palette", "page_outline",
    "image_crop", "page_element_screenshot", "page_components",
    "page_interact", "image_validate", "image_montage",
    "page_layout", "layout_diff",
}

PATH_KEYS = ("path", "script", "cwd", "file", "dir", "workdir")
VISUAL_OUTPUT_TOOLS = {"image_crop", "image_montage", "page_element_screenshot", "page_screenshot", "page_interact"}


class Policy:
    def __init__(self, root: Path | str, *, allow_outside_workspace: bool = False) -> None:
        self.root = Path(root).resolve()
        self.allow_outside_workspace = allow_outside_workspace

    def check(self, tool: str, raw_arguments: str, scope: tuple[str, ...] | list[str] = ()) -> str | None:
        try:
            args = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError:
            return "参数不是合法 JSON"
        if not isinstance(args, dict):
            return "参数必须是 JSON 对象"
        if tool == "page_interact" and "checkpoints" in args:
            try:
                args["checkpoints"] = checkpoint_map(args["checkpoints"])
            except ValueError as exc:
                return str(exc)

        restricted = (tool not in READONLY_TOOLS or (tool in VISUAL_OUTPUT_TOOLS and bool(args.get("output")))
                      or tool == "page_interact" and "checkpoints" in args)
        scope_roots = [(self.root / str(s)).resolve() for s in scope]
        allowed_roots = scope_roots if restricted and scope_roots else (
            [] if self.allow_outside_workspace else [self.root]
        )

        base = self._resolve(args.get("cwd"), self.root) if args.get("cwd") else self.root
        if args.get("cwd"):
            if not self.allow_outside_workspace and not self._inside(base, self.root):
                return f"工作目录越界：{base}"
            if restricted and allowed_roots and not self._workdir_allowed(base, allowed_roots):
                return f"工作目录不在授权范围：{base}"

        for label, raw_path, base_override in self._paths(args, base, tool):
            resolved = self._resolve(raw_path, base_override or base)
            # The project branch pointer is public metadata. Other Git files stay protected.
            if (tool == "read" and label == "path" and Path(raw_path) == Path(".git/HEAD")
                    and resolved == self.root / ".git/HEAD" and resolved.is_file()):
                continue
            problem = self._check_path(label, resolved, allowed_roots,
                                       restricted and label not in {"baseline_files", "candidate_files"})
            if problem:
                if tool == "page_screenshot" and label == "output":
                    return (problem + "。临时取证可省略 output，使用宿主分配的截图路径；"
                            "交付指定文件时，请使用派发授权的 .png 路径。")
                return problem
            if tool == "run_checks" and label.endswith(".script"):
                index = int(label.partition("[")[2].partition("]")[0])
                if not check_entry_allowed(resolved, args["checks"][index].get("args")):
                    return "run_checks 只允许执行项目检查脚本或声明的包测试"

        if tool == "git":
            try:
                argv = git_arguments(args.get("args", ""))
            except ValueError as exc:
                return str(exc)
            return self._check_git_paths(argv, base, allowed_roots)
        return None

    def _paths(self, args: dict, base: Path, tool: str = ""):
        """产出 (label, raw_path, base_override)；覆盖顶层与 run_checks 嵌套。"""
        registered = registry.REGISTRY.get(tool)
        workspace_paths = registered.workspace_paths if registered else {}
        for key in dict.fromkeys((*PATH_KEYS, *workspace_paths)):
            value = args.get(key)
            if value is None or value == "":
                value = workspace_paths.get(key)
            if isinstance(value, str) and value:
                yield key, value, self.root if key == "cwd" or key in workspace_paths else None
        image_keys = ("reference", "candidate") if tool in {"image_diff", "image_palette"} else ()
        if tool in VISUAL_OUTPUT_TOOLS:
            image_keys += ("output",)
        if tool == "page_interact" and isinstance(args.get("checkpoints"), dict):
            for target in args["checkpoints"]:
                yield "output", target, self.root
        for key in image_keys:
            value = args.get(key)
            if isinstance(value, str) and value:
                yield key, value, None
        list_keys = ("paths", "scripts", "baseline_files", "candidate_files") if tool == "run_checks" else ("paths", "scripts")
        if tool == "bash":
            list_keys += ("observe_outputs",)
        for key in list_keys:
            value = args.get(key)
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, str) and item:
                        yield key, item, None
        checks = args.get("checks")
        if isinstance(checks, list):
            for index, item in enumerate(checks):
                if not isinstance(item, dict):
                    continue
                for key in ("script", "cwd"):
                    value = item.get(key)
                    if isinstance(value, str) and value:
                        yield f"checks[{index}].{key}", value, self.root
        # 兼容旧字段：script 已在 PATH_KEYS

    def _check_path(self, label: str, resolved: Path, allowed_roots: list[Path], restricted: bool) -> str | None:
        if not self.allow_outside_workspace and not self._inside(resolved, self.root):
            return f"路径越界：{resolved}"
        working_directory = label == "cwd" or label.endswith(".cwd")
        allowed = (self._workdir_allowed(resolved, allowed_roots) if working_directory else
                   any(self._inside(resolved, base_root) for base_root in allowed_roots))
        if restricted and allowed_roots and not allowed:
            return f"路径不在授权范围：{resolved}"
        return protected_path_problem(resolved)

    def _workdir_allowed(self, path: Path, allowed_roots: list[Path]) -> bool:
        # cwd selects an execution location, not a file to modify. A project
        # ancestor is needed for builds/checks; unrelated directories stay denied.
        return any(self._inside(path, root) or self._inside(root, path) for root in allowed_roots)

    @staticmethod
    def _resolve(raw, base: Path) -> Path:
        candidate = Path(str(raw)).expanduser()
        return candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()

    def _check_git_paths(self, args: list[str], base: Path, allowed_roots: list[Path]) -> str | None:
        for cleaned in args:
            if cleaned.startswith("--") and "=" in cleaned:
                cleaned = cleaned.split("=", 1)[1]
            if not self._looks_like_path(cleaned):
                continue
            resolved = self._resolve(cleaned, base)
            if not self.allow_outside_workspace and not self._inside(resolved, self.root):
                return f"git 路径越界：{resolved}"
            if allowed_roots and not any(self._inside(resolved, base_root) for base_root in allowed_roots):
                return f"git 路径不在授权范围：{resolved}"
        return None

    @staticmethod
    def _looks_like_path(token: str) -> bool:
        if not token or token.startswith("-"):
            return False
        if token.startswith((".", "/", "~")) or token.startswith(("http://", "https://")):
            return True
        if "..." in token:                       # git range: main...feat
            return False
        if re.match(r"^[0-9A-Za-z_./~^@{}-]+\.\.[0-9A-Za-z_./~^@{}-]+$", token):
            # 无路径分隔符的 `1c0f8ab..HEAD` / `HEAD~1..HEAD` 是 revision，不是路径
            return "/" in token or "\\" in token
        return bool(re.match(r"^[A-Za-z]:[\\/]", token))

    @staticmethod
    def _inside(path: Path, base: Path) -> bool:
        try:
            path.relative_to(base)
            return True
        except ValueError:
            return False
