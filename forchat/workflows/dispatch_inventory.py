"""Validate the files and executable checks needed at dispatch."""
import json
from pathlib import Path

from ..check_specs import relative_check_path, resolve_check
from ..primitives.workspace import pinned_file


def empty_start(factory):
    """Describe the material available before the first fork, without running a probe."""
    root = getattr(factory, "repo", None)
    if not root:
        return False
    try:
        inputs = {Path(name) for name, _ in getattr(factory, "handoff_files", ())}
        for name in inputs:
            # A user attachment can itself be called brief.json.
            if (len(name.parts) != 3 or name.parts[0] != "forchat-input"
                    or name.name not in {"brief.json", "conversation.json"}):
                return False
        for path in Path(root).iterdir():
            if path.name == ".git" or (path.name == "forchat-input" and inputs):
                continue
            return False
        return True
    except OSError:
        return False


def check_declared_checks(workspace, checks, guard, child_scope, enabled, check_scope=None):
    if not isinstance(checks, list):
        return "", "required_checks 必须是检查对象数组"
    if not checks:
        return None
    if workspace is None:
        return "", "required_checks 需要已绑定的共享工作区才能在派发前核对"
    if not enabled:
        return "", "模板缺少 run_checks 工具"
    for item in checks:
        if not isinstance(item, dict) or not isinstance(item.get("script"), str) or not item["script"].strip():
            return "", "每条 required_checks 必须声明 script"
        script = item["script"]
        cwd = item.get("cwd") or ""
        if Path(script).anchor or not isinstance(cwd, str) or Path(cwd).anchor:
            return script, "检查脚本和 cwd 必须使用工作区相对路径"
        if check_scope is None and guard and (
            problem := guard("run_checks", json.dumps({"checks": [item]}, ensure_ascii=False), child_scope)
        ):
            return script, problem
        _, _, _, problem = resolve_check(workspace, item)
        if problem:
            return script, problem
    if check_scope is not None and guard and (
        problem := guard("run_checks", json.dumps(check_scope, ensure_ascii=False), child_scope)
    ):
        return checks[0]["script"] if len(checks) == 1 else "", problem
    return None


def command_paths(case, key):
    values = case.get(key, [])
    if not isinstance(values, list) or any(not relative_check_path(v) or Path(v) == Path(".")
                                           or any(c in v for c in "*?\x00") for v in values):
        raise ValueError(f"{key} 需要具体的工作区相对文件路径")
    return [Path(v).as_posix() for v in values]


def shared_inputs(args):
    """The host publishes pinned handoffs at the project root, outside Git."""
    paths = set()
    entries = args.get("required_inputs")
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, dict):
            try:
                path, _ = pinned_file(entry)
            except ValueError:
                continue
            if relative_check_path(path) and Path(path).parts[:1] == ("forchat-input",):
                paths.add(path)
    return paths


def unpublished_inputs(item, tracked, changed):
    if not isinstance(item, dict):
        return []
    files: list[str | None] = []
    shared = shared_inputs(item)
    for field in ("required_inputs", "required_reads"):
        entries = item.get(field, [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict):
                try:
                    path, _ = pinned_file(entry)
                except ValueError:
                    continue
            else:
                path = entry
            if not isinstance(path, str) or path not in shared:
                files.append(path)
    scope = item.get("check_scope")
    if isinstance(scope, dict):
        if isinstance(scope.get("baseline_files"),list):
            files.extend(scope["baseline_files"])
        checks = scope.get("checks")
        if isinstance(checks,list):
            files.extend(c.get("script") for c in checks if isinstance(c,dict))
    if isinstance(item.get("required_checks"),list):
        files.extend(c.get("script") for c in item["required_checks"] if isinstance(c,dict))
    return sorted({Path(f).as_posix() for f in files if relative_check_path(f)
                   and (Path(f).as_posix() not in tracked or Path(f).as_posix() in changed)})
