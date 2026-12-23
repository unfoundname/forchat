"""Read commits and explicitly linked runs from a project's local Git repository."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from subprocess import SubprocessError

from .atomic_file import write_atomic_text
from .primitives import EventLog
from .project_input import git_project_root, relative_project_file
from .project_preview_catalog import COMMIT, ProjectPreviewCatalog
from .project_tasks import ProjectTasks
from .project_working_directory import read_workspace_binding, resolve_snapshot_workspace
from .run_batch import RunBatch
from .secrets_runtime import redact_secrets
from .worktree import FROZEN_INPUT_SUBJECT, git_at


def _git(repo: Path, *args: str):
    return git_at(repo, "--no-pager", "--no-optional-locks", *args, timeout=5)


def _history_source(project_id: str, manager, sessions, run_id: str | None = None, checkout: Path | None = None):
    if checkout is not None:
        repo = git_project_root(checkout)
        branch, head = _head(repo) if repo else (None, None)
        refs = [{"name": branch, "commit": head}] if branch and head else []
        return repo, refs, {}, None, None
    tasks = getattr(manager, "project_tasks", None) or ProjectTasks(manager, sessions)
    previews = getattr(manager, "project_previews", None)
    catalog = previews.catalog if previews is not None else ProjectPreviewCatalog(sessions, tasks)
    repo, profile = catalog.profile(project_id, allow_snapshot_only=True)
    if repo is None:
        repo = git_project_root((tasks.binding(project_id) or {}).get("source"))
    registered = catalog.registered(profile)
    owned = set()
    if run_id is not None or registered:
        owned = {rid for session in sessions.list_sessions() if session.get("project_id") == project_id
                 for rid in session.get("run_ids", ()) if isinstance(rid, str)}
    private = None
    if run_id is not None:
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,199}", run_id):
            raise ValueError("运行 ID 无效")
        if not _owns_run(catalog, project_id, run_id, owned):
            raise ValueError("所选运行不属于此项目")
        directory = manager.runs_root.resolve() / run_id
        if directory.resolve() == directory and (directory / "project-git.json").is_file():
            return repo, [], {}, None, directory / "project-git.json"
        private = _run_repository(manager.runs_root, run_id, tasks, project_id)
        if private:
            repo = private
    linked = {sha: [rid] for sha, row in registered.items()
              if isinstance(rid := row.get("runId"), str) and (rid in owned or rid == run_id)}
    refs = [{"name": row["branch"], "commit": row["commit"]} for row in catalog.git_refs(repo)] if repo else []
    return repo, refs, linked, private, None


def project_git_changes(project_id: str, manager, sessions, commit: str, *, run_id=None, file=None, checkout=None) -> dict:
    """Read changed paths for a reachable project commit, relative to its first parent."""
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise ValueError("请选择有效的 Git 提交")
    repo, refs, linked, private, archive = _history_source(project_id, manager, sessions, run_id, checkout)
    if archive:
        try:
            archived = _read_archive(archive)
            if not any(row["id"] == commit for row in archived["commits"]):
                raise ValueError("此运行没有这条提交")
            linked, refs = {commit: [run_id]}, archived["refs"]
        except (OSError, KeyError, TypeError):
            raise ValueError("无法读取该运行已存档的 Git 提交") from None
    elif run_id and not private and run_id not in linked.get(commit, ()):
        raise ValueError("此运行没有这条提交")
    if repo is None or _git(repo, "cat-file", "-t", commit).stdout.strip() != "commit":
        raise ValueError("所选提交不在此项目的 Git 历史中")
    branches = _git(repo, "for-each-ref", "--count=1", "--format=%(objectname)", "--contains", commit, "refs/heads")
    if branches.returncode:
        raise ValueError("无法读取项目的 Git 分支")
    if (checkout is not None or not branches.stdout.strip()) and _git(repo, "merge-base", "--is-ancestor", commit, "HEAD").returncode:
        raise ValueError("所选提交不在此项目的 Git 历史中")
    options = ("diff-tree", "--root", "--diff-merges=first-parent", "--no-commit-id",
               "--no-ext-diff", "--no-textconv", "--no-renames", "-r")
    result = _git(repo, *options, "--name-status", "-z", commit, "--")
    if result.returncode:
        raise ValueError("无法读取提交的变更文件")
    fields = result.stdout.removesuffix("\x00").split("\x00") if result.stdout else []
    if len(fields) % 2:
        raise ValueError("Git 变更记录格式无效")
    limit = 200
    total = len(fields) // 2
    changes = [{"path": fields[index + 1], "status": fields[index]}
               for index in range(0, min(total, limit) * 2, 2)]
    metadata, _ = _commits(repo, ["--no-walk", commit], refs, linked, 1, 0, run_id, bool(private))
    if not metadata or metadata[0]["id"] != commit:
        raise ValueError("无法读取所选提交的详情")
    if private and not metadata[0]["parents"] and metadata[0]["title"] == FROZEN_INPUT_SUBJECT:
        raise ValueError("运行输入不属于 Worker 提交")
    if file is not None:
        if file not in fields[1::2]:
            raise ValueError("此文件不属于所选提交的变更")
        return _text_patch(repo, metadata[0], file, options)
    return {"commit": metadata[0], "changes": changes, "total": total, "hasMore": total > limit}


def _text_patch(repo, meta, name, options):
    """Use only bounded ordinary Git blobs. Never invoke user-defined file viewers."""
    path = relative_project_file(repo, name)
    if path is None or name != path.as_posix() or path.parts[0].casefold() == "forchat-input":
        raise ValueError("此文件不允许预览")
    commit = meta["id"]
    for revision in [commit, *meta["parents"][:1]]:
        entry = _git(repo, "--literal-pathspecs", "ls-tree", "-zl", revision, "--", name)
        if entry.returncode:
            raise ValueError("无法读取所选文件")
        if not entry.stdout:
            continue  # A new or deleted file is absent from one side.
        header, _, filename = entry.stdout.rstrip("\0").partition("\t")
        attrs = header.split()
        if (filename != name or len(attrs) != 4 or attrs[0] not in {"100644", "100755"}
                or attrs[1] != "blob" or not attrs[3].isdigit() or int(attrs[3]) > 256 * 1024):
            raise ValueError("只支持预览不超过 256 KiB 的普通文本文件")
    result = _git(repo, "--literal-pathspecs", "-c", "core.quotepath=false", *options, "--patch",
                  "--no-color", "--unified=3", commit, "--", name)
    if result.returncode or not result.stdout:
        raise ValueError("无法读取所选文件的差异")
    return {"commit": commit, "path": name, "patch": display_patch(result.stdout)}


def display_patch(text):
    if "\x00" in text or "\ufffd" in text or re.search(r"^Binary files .* differ$", text, re.M):
        raise ValueError("此文件为二进制或非 UTF-8 文本，无法逐行预览")
    if len(text) > 300_000 or text.count("\n") > 8_000:
        raise ValueError("差异过大，请在本地查看")
    return redact_secrets(text)


def _head(repo: Path) -> tuple[str | None, str | None]:
    symbolic = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = symbolic.stdout.strip() if symbolic.returncode == 0 else None
    revision = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if revision.returncode == 1 and branch:
        # A repository with an unborn branch has refs, but no current commit.
        return branch, None
    commit = revision.stdout.strip()
    if revision.returncode or not COMMIT.fullmatch(commit):
        raise ValueError("无法读取项目的当前 Git 提交")
    return branch, commit


def _owns_run(catalog: ProjectPreviewCatalog, project_id: str, run_id: str, session_runs: set[str]) -> bool:
    if run_id in session_runs:
        return True
    batch_id = RunBatch.batch_for_run(run_id)
    if not batch_id:
        return False
    for path, record in RunBatch(catalog.tasks.manager).records():
        if path.parent.name == batch_id:
            return any(item["id"] == project_id and any(a["run_id"] == run_id for a in item.get("attempts", []))
                       for item in record["projects"])
    return False


def _run_repository(runs_root: Path, run_id: str, tasks, project_id: str) -> Path | None:
    directory = runs_root.resolve() / run_id
    if directory.parent != runs_root.resolve() or directory.resolve() != directory:
        return None
    record = read_workspace_binding(directory)
    if record and record.get("mode") == "snapshot":
        if record.get("source") != (tasks.binding(project_id) or {}).get("source"):
            raise ValueError("原项目工作树不再属于当前目录")
        repo = git_project_root(resolve_snapshot_workspace(directory))
    else:
        repo = git_project_root(directory / "workspace")
    if repo is None or not (repo / ".git").is_dir():
        return None
    with closing(EventLog.iter_existing(directory)) as events:
        limits = next((event for event in events if event.get("type") == "run_resource_limits"), {})
    return repo if limits.get("seeded_worktrees") is True else None


def _run_revisions(repo: Path, branch: str | None, linked_commits: list[str], private: bool) -> list[str]:
    if private:
        # A fresh private repository contains a single generated input commit.
        # Exclude that seed, while retaining genuinely authored orphan commits.
        revisions = [branch] if branch else ["--branches", "HEAD"]
        seeds = _git(repo, "log", "--max-parents=0", "--format=%H", "--no-show-signature",
                     f"--grep=^{FROZEN_INPUT_SUBJECT}$", "--author=^ForChat <run@forchat[.]invalid>", *revisions)
        if seeds.returncode:
            raise ValueError("无法读取运行的 Git 起点")
        exclusions = ["^" + sha for sha in seeds.stdout.splitlines() if COMMIT.fullmatch(sha)]
        # Preserve ancestry across local branches when commits share a timestamp.
        return ["--date-order", *revisions, *exclusions]
    if branch:
        linked_commits = [
            sha for sha in linked_commits if _git(repo, "merge-base", "--is-ancestor", sha, branch).returncode == 0
        ]
    return ["--no-walk=sorted", "--ignore-missing", *linked_commits] if linked_commits else []


def _commits(repo: Path, revisions: list[str], refs: list[dict], linked: dict[str, list[str]],
             limit: int | None, offset: int, run_id: str | None, private: bool) -> tuple[list[dict], bool]:
    # Profile registrations are bounded by the catalog; discard stale or non-commit
    # objects before slicing so they cannot replace real commits on a page.
    explicit = run_id is not None and not private
    paging = [] if explicit or limit is None else [f"--max-count={limit + 1}", f"--skip={offset}"]
    log = _git(repo, "log", "-z", "--no-color", "--no-decorate", "--no-notes", "--no-show-signature",
               "--no-patch", "--encoding=UTF-8", "--format=tformat:%H%x00%P%x00%s%x00%an%x00%ct",
               *paging, *revisions, "--")
    if log.returncode:
        raise ValueError("无法读取项目的 Git 提交记录")

    names = defaultdict(list)
    for ref in refs:
        names[ref["commit"]].append(ref["name"])
    fields = log.stdout.removesuffix("\x00").split("\x00") if log.stdout else []
    if len(fields) % 5:
        raise ValueError("Git 提交记录格式无效")
    commits = []
    for index in range(0, len(fields), 5):
        commit, parents, title, author, timestamp = fields[index:index + 5]
        run_ids = [run_id] if private else linked.get(commit, [])
        if explicit and run_id not in run_ids:
            continue
        parent_ids = parents.split()
        if not all(COMMIT.fullmatch(item) for item in [commit, *parent_ids]):
            raise ValueError("Git 提交标识无效")
        try:
            created = int(timestamp)
        except ValueError:
            raise ValueError("Git 提交时间无效") from None
        commits.append({"id": commit, "parents": parent_ids, "title": title[:2000], "author": author[:200],
                        "createdAt": created, "refs": names[commit], "runIds": run_ids})
    if explicit:
        commits = commits[offset:]
    return commits[:limit], limit is not None and len(commits) > limit


def _project_heads(repo: Path) -> tuple[str | None, str | None, list[dict]]:
    branch, head = _head(repo)
    result = _git(repo, "for-each-ref", "--format=%(objectname)%09%(refname:lstrip=2)", "refs/heads/")
    if result.returncode:
        raise ValueError("无法读取 Git 分支")
    refs = []
    for line in result.stdout.splitlines():
        commit, separator, name = line.partition("\t")
        if not separator or not COMMIT.fullmatch(commit):
            raise ValueError("无法识别 Git 分支")
        refs.append({"name": name, "commit": commit})
    return branch, head, refs


def capture_project_git_start(run: Path, source: Path) -> None:
    """Pin the caller's existing commits before a bound project's first worker starts."""
    path = run / "project-git-start.json"
    if path.exists():
        return
    repo = git_project_root(source)
    heads = set()
    if repo is not None:
        try:
            _, head, refs = _project_heads(repo)
        except (ValueError, OSError, SubprocessError):
            return  # An unreadable baseline must never attribute old commits to the run.
        heads.update(item["commit"] for item in refs)
        if head:
            heads.add(head)
    write_atomic_text(path, json.dumps(sorted(heads)))


def capture_project_git_end(run: Path, source: Path) -> None:
    """Keep the authored range readable after branches are reset or the project moves."""
    baseline = run / "project-git-start.json"
    if not baseline.is_file() or baseline.resolve() != baseline:
        return
    repo = git_project_root(source)
    if repo is None:
        return
    try:
        exclude = json.loads(baseline.read_bytes())
        if not isinstance(exclude, list) or not all(isinstance(sha, str) and COMMIT.fullmatch(sha) for sha in exclude):
            return
        branch, head, refs = _project_heads(repo)
        heads = {item["commit"] for item in refs}
        if head:
            heads.add(head)
        selectors = ["--date-order", *sorted(heads), *("^" + sha for sha in exclude)]
        commits = []
        if heads - set(exclude):
            commits, _ = _commits(repo, selectors, refs, {}, None, 0, run.name, True)
        archive = {"defaultRef": branch, "refs": refs, "commits": commits}
        write_atomic_text(run / "project-git.json", json.dumps(archive, ensure_ascii=False))
    except (ValueError, OSError, SubprocessError):
        return  # Repository metadata is optional; never change the project or the delivery verdict.


def _read_archive(path: Path) -> dict:
    if path.resolve(strict=True) != path:
        raise ValueError("运行的 Git 记录不可读取")
    return json.loads(path.read_bytes())


def _archived_history(path: Path, ref: str | None, offset: int, limit: int) -> dict:
    archive = _read_archive(path)
    refs = archive["refs"]
    rows = archive["commits"]
    if ref is not None:
        head = next((item["commit"] for item in refs if item["name"] == ref), None)
        if head is None:
            raise ValueError("请选择此项目的本地 Git 分支")
        reachable, filtered = {head}, []
        # --date-order visits children before parents.
        for row in rows:
            if row["id"] in reachable:
                filtered.append(row)
                reachable.update(row["parents"])
        rows = filtered
    return {"available": True, "defaultRef": archive["defaultRef"], "refs": refs,
            "commits": rows[offset:offset + limit], "hasMore": offset + limit < len(rows)}


def project_git_history(project_id: str, manager, sessions, *, ref: str | None = None,
                        limit: int = 40, offset: int = 0, run_id: str | None = None,
                        all_branches: bool = False, checkout=None) -> dict:
    """Return selected local history; client-supplied branch names never enter argv."""
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("无效的 Git 历史分页")
    if ref is not None and not isinstance(ref, str):
        raise ValueError("请选择此项目的本地 Git 分支")
    if type(all_branches) is not bool or (all_branches and (ref is not None or run_id is not None)):
        raise ValueError("全部分支不能同时限定单个分支或运行")
    try:
        repo, refs, linked, private, archive = _history_source(project_id, manager, sessions, run_id, checkout)
        if archive is not None:
            return _archived_history(archive, ref, offset, limit)
        if repo is None:
            return {"available": False, "defaultRef": None, "refs": [], "commits": [], "hasMore": False}
        revisions = {row["name"]: row["commit"] for row in refs}
        if ref is not None and ref not in revisions:
            raise ValueError("请选择此项目的本地 Git 分支")
        branch, head = _head(repo)
        selected = revisions[ref] if ref else head
        selectors = [selected] if selected else []
        if run_id is not None:
            selectors = _run_revisions(repo, revisions.get(ref), [sha for sha, ids in linked.items() if run_id in ids],
                                       private is not None)
        elif all_branches and (head or refs):
            # Include detached HEAD as well as every local branch. Date order keeps
            # children before parents even when concurrent workers share timestamps.
            selectors = ["--date-order", "--branches", *selectors]
        commits, more = [], False
        if selectors:
            commits, more = _commits(repo, selectors, refs, linked, limit, offset, run_id, private is not None)
    except (KeyError, TypeError, OSError, SubprocessError):
        raise ValueError("无法读取项目的 Git 历史") from None
    return {"available": True, "defaultRef": branch if branch in revisions else None,
            "refs": refs, "commits": commits, "hasMore": more}
