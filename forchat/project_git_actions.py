"""Owner actions on the bound checkout. The client chooses operations, never argv or a Git directory."""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

from .atomic_file import ordinary_project_file, read_regular_file
from .project_documents import WorkspaceConflict, project_path
from .project_git_history import display_patch
from .project_input import git_project_root
from .tools.git import commit_arguments
from .worktree import git_at

_OPTIONS = (
    "--no-pager",
    "--literal-pathspecs",
    "-c",
    "core.quotepath=false",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "credential.interactive=false",
    "-c",
    "core.editor=true",
)
_ACTIONS = {
    "stage": {"paths"},
    "unstage": {"paths"},
    "switch": {"branch"},
    "branch": {"branch"},
    "merge": {"branch"},
    "commit": {"message"},
    "revert": set(),
    "abort": set(),
    "continue": set(),
    "fetch": {"remote"},
    "pull": {"remote"},
    "push": {"remote"},
}
_CHANGES = {"switch", "branch", "merge", "revert", "abort", "continue", "pull"}


def _call(root, *args, identity=False):
    timeout = 90 if args[0] in ("fetch", "pull", "push") else 30
    command = commit_arguments(list(args), root, root, time.monotonic() + timeout) if identity else args
    result = git_at(root, *_OPTIONS, *command, timeout=timeout)
    if result.returncode:
        reason = (result.stderr or result.stdout).strip()[-800:]
        reason = re.sub(r"(https?://)[^/\s]+@", r"\1***@", reason)
        raise WorkspaceConflict(reason or f"Git 操作失败，退出码 {result.returncode}。")
    return result.stdout


def _operation(root):
    folder = Path(_call(root, "rev-parse", "--absolute-git-dir").strip())
    for file, kind in (
        ("MERGE_HEAD", "merge"),
        ("REVERT_HEAD", "revert"),
        ("rebase-merge", "other"),
        ("rebase-apply", "other"),
        ("CHERRY_PICK_HEAD", "other"),
    ):
        if (folder / file).exists():
            return kind
    return None


def _rows(root, raw, signature):
    head = branch = upstream = None
    ahead = behind = hidden = 0
    blocked = False
    changes = []
    for row in raw.split("\0"):
        if row.startswith("# branch.oid "):
            head = row.split(" ", 2)[-1]
            if head == "(initial)":
                head = None
            continue
        if row.startswith("# branch.head "):
            branch = row.split(" ", 2)[-1]
            if branch == "(detached)":
                branch = None
            continue
        if row.startswith("# branch.upstream "):
            upstream = row.split(" ", 2)[-1]
            continue
        if row.startswith("# branch.ab "):
            ahead, behind = (abs(int(n)) for n in row.split(" ")[-2:])
            continue
        if not row or row.startswith("#"):
            continue
        tag = row[0]
        if tag == "?":
            name = row[2:]
            index, worktree = "", "?"
        elif tag in ("1", "u"):
            parts = row.split(" ", 10 if tag == "u" else 8)
            name = parts[-1]
            index, worktree = [v if v != "." else "" for v in parts[1]]
        else:
            raise ValueError("Git 变更记录格式不受支持。")
        try:
            path = project_path(root, name)
            target = root / path
            if target.exists() or target.is_symlink():
                if not ordinary_project_file(root, path):
                    raise ValueError
                stat = target.stat()
                signature.update(f"{stat.st_mtime_ns}:{stat.st_size}:{stat.st_ino}".encode())
        except (OSError, ValueError, RuntimeError):
            hidden += 1
            blocked = blocked or bool(index)
            continue
        changes.append({"path": name, "index": index, "worktree": worktree, "conflict": tag == "u"})
    return {
        "head": head,
        "branch": branch,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "changes": changes,
        "hidden": hidden,
        "blockedIndex": blocked,
    }


def status(root):
    if not git_project_root(root):
        if (root / ".git").is_symlink() or (root / ".git").exists():
            raise ValueError("这个 Git 目录不可用。")
        return {"available": False, "version": "empty", "changes": [], "branches": [], "remotes": []}
    raw = _call(
        root,
        "--no-optional-locks",
        "status",
        "--porcelain=v2",
        "-z",
        "--branch",
        "--no-renames",
        "--untracked-files=all",
        "--ignore-submodules=dirty",
    )
    refs = _call(root, "for-each-ref", "--format=%(refname:strip=2)%00%(objectname)", "refs/heads")
    remotes = _call(root, "remote").splitlines()
    operation = _operation(root)
    digest = hashlib.sha256((raw + "\0" + refs + "\0" + str(operation) + "\0" + "\0".join(remotes)).encode())
    rows = _rows(root, raw, digest)
    branches = [
        {"name": line.split("\0")[0], "head": line.split("\0")[1]}
        for line in refs.splitlines()
        if "\0" in line
    ]
    return {
        **rows,
        "available": True,
        "version": digest.hexdigest(),
        "operation": operation,
        "branches": branches,
        "remotes": remotes,
    }


def _diff(root, state, data):
    name = data.get("path")
    area = data.get("area")
    if area not in ("index", "worktree") or set(data) != {"path", "area"}:
        raise ValueError("请选择暂存区或工作区中的文件。")
    current = next((r for r in state["changes"] if r["path"] == name), None)
    if not current or not current[area]:
        raise WorkspaceConflict("文件状态已变更。")
    if current[area] == "?":
        relative = project_path(root, name)
        target = ordinary_project_file(root, relative)
        content = read_regular_file(target, 256 * 1024) if target else None
        if content is None:
            raise ValueError("新文件过大，无法预览差异。")
        text = content.decode("utf-8-sig", errors="replace")
        patch = (
            "--- /dev/null\n+++ b/" + name + "\n" + "".join("+" + line + "\n" for line in text.splitlines())
        )
    else:
        patch = _call(
            root,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            *(["--cached"] if area == "index" else []),
            "--",
            name,
        )
    return {"path": name, "area": area, "patch": display_patch(patch), "version": state["version"]}


def _paths(state, data, stage):
    names = data["paths"]
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(n, str) for n in names)
        or len(names) != len(set(names))
        or sum(len(name) + 3 for name in names) > 24_000
    ):
        raise ValueError("请选择要操作的文件。文件过多时请分批操作。")
    choices = {
        r["path"]
        for r in state["changes"]
        if (r["worktree"] or r["conflict"] if stage else r["index"] and not r["conflict"])
    }
    if not set(names).issubset(choices):
        raise WorkspaceConflict("选中的文件已变化或不属于当前变更。")
    return names


def _branch(root, state, data, action):
    name = data["branch"]
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 180
        or name.startswith("-")
        or name.startswith("@{")
    ):
        raise ValueError("无效的分支名称。")
    local = {row["name"] for row in state["branches"]}
    if action == "branch":
        if name in local or name == state["branch"]:
            raise WorkspaceConflict("分支已存在。")
        _call(root, "check-ref-format", "refs/heads/" + name)
        _call(root, "switch", "-c", name)
    elif name not in local or name == state["branch"]:
        raise ValueError("请选择其他本地分支。")
    elif action == "switch":
        _call(root, "switch", "--no-guess", name)
    else:
        _call(root, "merge", "--no-edit", "refs/heads/" + name, identity=True)


def _remote(root, state, data, action):
    remote = data["remote"]
    if (
        not isinstance(remote, str)
        or remote not in state["remotes"]
        or not re.fullmatch(r"[\w][\w.-]*", remote)
    ):
        raise ValueError("请选择此仓库已配置的远端。")
    if action == "fetch":
        _call(root, "fetch", "--no-recurse-submodules", remote)
        return
    branch = state["branch"]
    if not branch or not state["head"]:
        raise ValueError("请先提交到本地分支。")
    if action == "pull":
        _call(
            root,
            "pull",
            "--ff-only",
            "--no-rebase",
            "--no-recurse-submodules",
            remote,
            "refs/heads/" + branch,
        )
    else:
        _call(root, "push", "--set-upstream", remote, "refs/heads/" + branch + ":refs/heads/" + branch)


def git_workspace(root, data, write, *, active=False):
    current = status(root)
    if not write:
        return current if not data else _diff(root, current, data)
    action = data.get("action")
    if data.get("version") != current["version"]:
        raise WorkspaceConflict("Git 状态已改变，未执行操作。请核对当前变更。")
    if action == "init" and not current["available"] and set(data) == {"action", "version"}:
        _call(root, "init", "--quiet", "--template=", "--initial-branch=main")
        return status(root)
    if (
        not current["available"]
        or not isinstance(action, str)
        or action not in _ACTIONS
        or set(data) != _ACTIONS[action] | {"action", "version"}
    ):
        raise ValueError("Git 操作不可用或参数不匹配。")
    if active and action in _CHANGES:
        raise WorkspaceConflict("当前项目有任务正在运行，请在交付后切换或合并工作区。")
    operation = current["operation"]
    if operation and action not in ("stage", "unstage", "continue", "abort"):
        raise WorkspaceConflict("请先解决当前合并或撤销操作。")
    if action in ("switch", "merge", "revert", "pull") and any(
        r["index"] or r["worktree"] not in ("", "?") for r in current["changes"]
    ):
        raise WorkspaceConflict("请先提交已修改的文件。")
    if action in ("commit", "continue", "revert", "merge", "push") and current["blockedIndex"]:
        raise WorkspaceConflict("暂存区含不可查看的文件，请先在本机核对。")
    if action in ("commit", "continue"):
        actual = _call(
            root,
            "diff",
            "--cached",
            "--name-only",
            "--no-renames",
            "-z",
            "--ignore-submodules=none",
            "--no-ext-diff",
            "--no-textconv",
        )
        shown = {row["path"] for row in current["changes"] if row["index"]}
        if set(actual.removesuffix("\0").split("\0") if actual else []) != shown:
            raise WorkspaceConflict("实际暂存内容与列表不一致，请先核对差异。")
    if action in ("stage", "unstage"):
        names = _paths(current, data, action == "stage")
        if action == "stage":
            _call(root, "add", "--", *names)
        elif current["head"]:
            _call(root, "restore", "--staged", "--", *names)
        else:
            _call(root, "rm", "--cached", "--", *names)
    elif action == "commit":
        message = data["message"]
        if not isinstance(message, str) or not 0 < len(message.strip()) <= 4096 or "\0" in message:
            raise ValueError("请输入提交说明。")
        if not any(r["index"] for r in current["changes"]):
            raise WorkspaceConflict("没有已暂存的变更。")
        _call(root, "commit", "-m", message.strip(), identity=True)
    elif action in ("switch", "merge", "branch"):
        _branch(root, current, data, action)
    elif action == "revert":
        if not current["head"]:
            raise WorkspaceConflict("当前没有可撤销的提交。")
        parents = _call(root, "rev-list", "--parents", "-1", current["head"]).split()[1:]
        mainline = ["--mainline", "1"] if len(parents) > 1 else []
        _call(root, "revert", "--no-edit", *mainline, current["head"], identity=True)
    elif action in ("abort", "continue"):
        if operation not in ("merge", "revert"):
            raise WorkspaceConflict("当前没有可处理的合并或撤销。")
        if action == "abort":
            _call(root, operation, "--abort")
        elif operation == "merge":
            _call(root, "commit", "--no-edit", identity=True)
        else:
            _call(root, "revert", "--continue", identity=True)
    else:
        _remote(root, current, data, action)
    return status(root)
