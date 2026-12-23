"""Desktop diagnostics and one-shot permissions for host-registered checks."""

from __future__ import annotations

from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from subprocess import SubprocessError
from urllib.parse import parse_qs, urlsplit

from .project_input import git_project_root
from .project_source_http import project_directory
from .project_working_directory import read_workspace_binding, resolve_snapshot_workspace
from .run_charges import expense_ledger
from .run_definition import load_definition
from .session_request import reject_mutation_request, session_browser_request
from .trigger_http import _read_json
from .workflow_package import SAFE_ID
from .worktree import git_at


@lru_cache(maxsize=512)
def _delta(repo: Path, before: str, after: str):
    """Compare immutable Git objects. No build input equivalence is inferred."""
    if before == after:
        return "same", 0
    result = git_at(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--name-only",
        "-z",
        before,
        after,
        "--",
        timeout=3,
    )
    if result.returncode or result.stdout and not result.stdout.endswith("\0"):
        raise ValueError("无法比较打包提交")
    changed = [Path(name) for name in result.stdout.split("\0") if name]
    categories = set()
    for path in changed:
        if path.suffix.lower() in (".md", ".markdown", ".rst"):
            categories.add("docs")
        elif set(part.lower() for part in path.parts[:-1]) & {"tests", "test", "__tests__", "spec"} or any(
            marker in path.name.lower() for marker in (".spec.", ".test.")
        ):
            categories.add("tests")
        else:
            return "other", len(changed)
    if not categories:
        return "same", 0
    return (next(iter(categories)) if len(categories) == 1 else "docsTests"), len(changed)


def _package_changes(manager, directory, view):
    if view["packageCount"] < 2:
        return
    try:
        binding = read_workspace_binding(directory) or {}
        if binding.get("mode") == "live":
            repo = project_directory(manager.project_tasks, binding["project_id"])
        elif binding.get("mode") == "snapshot":
            repo = resolve_snapshot_workspace(directory)
        else:
            return
        if not repo or not git_project_root(repo):
            return
    except (LookupError, ValueError, RuntimeError, OSError, SubprocessError):
        return
    for row in view["workers"]:
        calls = row["packages"]
        for previous, call in pairwise(calls[-33:]):
            if not previous["commit"] or not call["commit"]:
                continue
            try:
                call["delta"], call["changed"] = _delta(repo, previous["commit"], call["commit"])
            except (OSError, RuntimeError, ValueError, SubprocessError):
                continue


def diagnostics_get(handler, path, manager):
    parts = path.strip("/").split("/")
    global_cost = parts == ["insights", "expenses"]
    if not global_cost and (
        len(parts) != 3
        or (parts[0], parts[2])
        not in (("runs", "diagnostics"), ("workflows", "performance"), ("projects", "expenses"))
    ):
        return False
    group, key = parts[:2]
    if not SAFE_ID.fullmatch(key):
        handler._json(400, {"error": "无效的资源标识。"})
        return True
    insights = manager.run_insights
    try:
        result = None
        if group == "runs":
            directory = manager._run_directory(key)
            if directory:
                result = insights.diagnostics(directory)
                if result and manager.project_workspace.available(handler):
                    result = dict(result)
                    _package_changes(manager, directory, result)
                    if policy := _access(manager, key):
                        result["testMedia"] = policy.snapshot()
        elif group == "workflows":
            if package := manager.workflow_path(key):
                definition = load_definition(package)
                result = {"id": key, "version": definition.version, **insights.profiles(definition)}
        elif global_cost or any(p["id"] == key for p in insights.sessions.list_projects()):
            query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True, max_num_fields=5)
            period = query.get("period", ["all"])
            if (
                len(period) != 1
                or period[0] not in {"today", "week", "month", "all"}
                or set(query) - {"period"}
            ):
                handler._json(400, {"error": "请选择有效的统计时段。"})
                return True
            result = expense_ledger(insights.snapshot(ledger=True), period[0], None if global_cost else key)
        handler._json(200 if result else 404, result or {"error": "找不到对应记录。"})
    except (KeyError, ValueError, RuntimeError, TypeError, OSError, SubprocessError):
        handler._json(503, {"error": "记录暂时无法读取，保留上一次结果。"})
    return True


def _access(manager, run):
    return getattr(manager._runtimes.get(run), "test_media", None)


def media_post(handler, path, manager):
    parts = path.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "runs" or parts[2] != "test-media":
        return False
    if not session_browser_request(handler) or not manager.project_workspace.available(handler):
        reject_mutation_request(handler, 403, "仅本机受信任的工作区可授权检查。")
        return True
    body = _read_json(handler, max_bytes=1024)
    if body is None:
        return True
    if (
        set(body) != {"worker", "scope", "check", "allow"}
        or type(body["allow"]) is not bool
        or not all(isinstance(body[k], str) and body[k] for k in ("worker", "scope", "check"))
    ):
        handler._json(400, {"error": "请选择本次运行已登记的检查。"})
        return True
    policy = _access(manager, parts[1])
    try:
        if not policy:
            raise ValueError("运行已结束或当前服务不支持该授权。")
        policy.set_next(body["worker"], body["scope"], body["check"], body["allow"])
        handler._json(200, policy.snapshot().get(body["worker"], {"next": None}))
    except ValueError as exc:
        handler._json(409, {"error": str(exc)})
    return True
