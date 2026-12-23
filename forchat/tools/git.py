"""git：受限的版本控制工具。

真实项目离不开分支/提交/worktree，但把裸 shell 交给模型太危险。
所以这里只放行一个**子命令白名单**，其余一律拒绝并给出可用列表。
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from forchat import subproc

from ..isolation import workspace
from ..primitives.git_args import git_inspection_arguments, git_query, git_tool_preflight
from ..registry import tool
from ..text import clip_text
from ..worktree import DEFAULT_PROJECT_GIT_IDENTITY, git_at

TIMEOUT = 60


def commit_arguments(parts: list[str], repo: Path, work_dir: Path, deadline: float) -> list[str]:
    def config(*args):
        return git_at(repo, "config", *args, timeout=deadline - time.monotonic(), cwd=work_dir)

    # Let Git resolve conditional includes and worktree config for this exact checkout.
    keys = config("--includes", "--name-only", "--null", "--get-regexp", r"^user\.(name|email|useconfigonly)$")
    if keys.returncode not in (0, 1):
        return parts
    present = set(keys.stdout.split("\0"))
    missing = [(key, value) for key, value in DEFAULT_PROJECT_GIT_IDENTITY if key not in present]
    if not missing:
        return parts
    if "user.useconfigonly" in present:
        strict = config("--includes", "--type=bool", "--get", "user.useConfigOnly")
        if strict.returncode or strict.stdout.strip() != "false":
            return parts

    # Native author.* and committer.* settings still override user.* for their respective roles.
    prefix = [arg for key, value in missing for arg in ("-c", f"{key}={value}")]
    return [*prefix, *parts]


@tool(
    description="在项目仓库里执行受限的 git 命令（白名单子命令）。"
                "用于建分支、加 worktree、提交、看 diff。用 ls-tree -l HEAD -- 文件 查看提交中的文件大小。"
                "交付时先用 git add -- 指定文件，再用 git commit -m 提交。宿主会按候选文件和基准核对已有检查回执。"
                "Windows 项目切片逐个 merge 已验收的提交，并在冲突时停下定位，保留此前已经合入的结果。",
    params={
        "args": "git 子命令与参数，优先用数组，例如 [\"add\",\"--\",\"release notes.txt\"]。"
                "也接受加引号分组的命令字符串。",
        "cwd": "工作树的工作区相对目录。默认用派单绑定的目录；不要把 git -C 写进 args。",
    },
)
def git(args: str | list[str] = "", cwd: str = "") -> str:
    parts, problem = git_tool_preflight(args)
    if problem:
        return problem

    base = workspace().resolve()
    work_dir = (base / cwd).resolve() if cwd else base
    object_type_query = parts[:2] == ["cat-file", "-t"]
    ancestry_query = parts[:2] == ["merge-base", "--is-ancestor"]
    try:
        work_dir.relative_to(base)
    except ValueError:
        return f"错误：cwd 越界：{work_dir}"
    if not work_dir.is_dir():
        return f"错误：目录不存在 {work_dir}"

    repo = work_dir
    while not (repo / ".git").exists():
        if repo == base:
            return "错误：工作区内没有 Git 仓库"
        repo = repo.parent

    try:
        timeout = float(os.environ.get("FORCHAT_GIT_TIMEOUT", TIMEOUT))
        if git_query(parts):
            parts = git_inspection_arguments(parts)
        invocation, remaining = parts, timeout
        if parts[0] == "commit":
            deadline = time.monotonic() + timeout
            invocation = commit_arguments(parts, repo, work_dir, deadline)
            remaining = deadline - time.monotonic()
        proc = git_at(repo, *invocation, timeout=remaining, cwd=work_dir)
    except subprocess.TimeoutExpired as exc:
        return f"错误：git {parts[0]} 超时（>{timeout:g}s）：{getattr(exc, 'details', '')}"
    except subproc.Cancelled:
        return "错误：已取消（worker 被停止）"
    except subproc.SandboxUnavailable as exc:
        return f"错误：沙箱不可用，命令未执行（fail-closed）：{exc}"
    except FileNotFoundError:
        return "错误：Worker 环境无法找到 Git 可执行文件，请由宿主检查运行时与 PATH。"
    except OSError as exc:
        return f"错误：无法执行 git：{exc}"

    out = (proc.stdout or "").strip()
    if proc.stderr and proc.stderr.strip():
        out += "\n[stderr]\n" + proc.stderr.strip()
    out = out or "（无输出）"
    out = clip_text(out, 4000, "git 输出")
    if ancestry_query and proc.returncode == 1 and out == "（无输出）":
        return "祖先关系：否\n[exit code 1]\n" + out
    if proc.returncode:
        out = f"[exit code {proc.returncode}]\n{out}"
        if object_type_query and "could not get object info" in (proc.stderr or ""):
            out += "\n对象不在当前仓库。隔离快照的来源 SHA 用于追溯；以 git rev-parse HEAD 确认本轮工作树。"
    return out
