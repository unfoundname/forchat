"""Git worktree lifecycle used for per-worker project isolation."""
from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError, TimeoutExpired

from . import subproc
from .atomic_file import native_path, open_resolved_file, ordinary_project_file
from .check_evidence import file_fingerprints, valid_png
from .env_scrub import clean_environ
from .workspace_scan import protected_path_problem

FROZEN_INPUT_SUBJECT = "Frozen project input"
DEFAULT_PROJECT_GIT_IDENTITY = (("user.name", "ForChat"), ("user.email", "run@forchat.invalid"))
# Every host observation must use the same Git objects. A project's local
# replacement refs may affect a user's own shell, never an acceptance receipt.
_GIT_OPTIONS: tuple[str, ...] = ("--no-replace-objects",)
if os.name == "nt":
    _GIT_OPTIONS += ("-c", "core.longpaths=true")


class GitQueryTimeout(TimeoutExpired):
    def __init__(self, cause, seconds, cwd, stages):
        super().__init__(cause.cmd, cause.timeout, cause.output, cause.stderr)
        self.details = f"目录 {cwd}，用时 {seconds:.2f}s，沙箱阶段 {stages or ['未收到启动器标记']}"

    def __str__(self):
        return f"{super().__str__()}；{self.details}"


def _git_environment() -> dict[str, str]:
    return {key: value for key, value in clean_environ().items() if not key.upper().startswith("GIT_")}


def git_at(repo: Path, *args: str, timeout: float, cwd: Path | None = None):
    # Pin the repository even when this directory is nested inside a different checkout.
    relative = Path(os.path.relpath(repo, cwd or repo))
    started = time.perf_counter()
    try:
        result = subproc.run(
            ["git", f"--git-dir={relative / '.git'}", f"--work-tree={relative}", *_GIT_OPTIONS, *args],
            cwd=cwd or repo, timeout=timeout, exclude_env_prefixes=("GIT_",),
            env_defaults={"FORCHAT_GIT_TIMING": "1"},
        )
    except TimeoutExpired as exc:
        diagnostic = exc.stderr or ""
        if isinstance(diagnostic, bytes):
            diagnostic = diagnostic.decode("utf8", "replace")
        stages = [line for line in diagnostic.splitlines() if line.startswith("FORCHAT_GIT_STAGE ")]
        raise GitQueryTimeout(exc, time.perf_counter()-started, cwd or repo, stages) from exc
    lines = result.stderr.splitlines(keepends=True)
    setattr(result, "sandbox_stages", [line.strip() for line in lines if line.startswith("FORCHAT_GIT_STAGE ")])
    result.stderr = "".join(line for line in lines if not line.startswith("FORCHAT_GIT_STAGE "))
    return result


def ignored_paths(checkout: Path, paths: list[str]) -> set[str]:
    if not paths:
        return set()
    result = git_at(checkout, "-c", "core.quotepath=false", "check-ignore", "--", *paths, timeout=15)
    if result.returncode not in (0, 1):
        raise ValueError("无法核对 Git 忽略规则")
    return set(result.stdout.splitlines())


def tracked_files_at(root: Path, commit: str, paths=()) -> set[str]:
    """List the exact, committed descendants of literal paths, without untracked files."""
    query = git_at(root, "--literal-pathspecs", "ls-tree", "-r",
                   "--name-only", "-z", commit, "--", *paths, timeout=30)
    if query.returncode or "\ufffd" in query.stdout or (query.stdout and not query.stdout.endswith("\0")):
        raise ValueError(query.stderr or "无法读取该提交的完整文件列表")
    return set(query.stdout.split("\0")) - {""}


def tracked_changes(checkout: Path) -> list[str] | None:
    """Inspect only tracked files, preserving exact Unicode paths on Windows."""
    state = git_at(checkout, "--no-optional-locks", "status", "--porcelain=v1", "-z",
                   "--no-renames", "--untracked-files=no", timeout=10)
    if state.returncode:
        return None
    return [record[3:] for record in state.stdout.split("\0") if record]


def _git_directory(checkout: Path) -> Path:
    marker = checkout / ".git"
    if marker.is_dir():
        return marker.resolve(strict=True)
    prefix = "gitdir: "
    line = os.fsdecode(marker.read_bytes().rstrip(b"\r\n"))
    if not line.startswith(prefix) or not line[len(prefix):]:
        raise ValueError(f"invalid Git worktree marker: {marker}")
    return (checkout / line[len(prefix):]).resolve(strict=True)


def initialize_snapshot_repository(workspace: Path, *, empty: bool = False) -> None:
    """Give a freshly staged project its own history, starting at the frozen bytes."""
    if any(name.casefold() == ".git" for _, dirs, files in os.walk(native_path(workspace))
           for name in (*dirs, *files)):
        raise ValueError("预备项目不能包含外部 Git 元数据")
    env = _git_environment()
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        # Reftable creates temporary files during init, before local config exists.
        result = subproc.run(["git", *_GIT_OPTIONS, *args], cwd=workspace, timeout=120, env=env)
        if result.returncode:
            raise RuntimeError("无法建立项目的运行仓库：" + (result.stderr or result.stdout)[-800:])

    # In an AppContainer the ancestors of the repository need not be readable.
    # Reftable avoids Git's loose-ref lock traversal outside that boundary.
    ref_format = ["--ref-format=reftable"] if os.name == "nt" else []
    git("init", *ref_format, "--quiet", "--template=", "--initial-branch=integration")
    if os.name == "nt":
        git("config", "--local", "core.longpaths", "true")
        # Independent worktrees still share a single reftable writer lock.
        # Let Git wait on contention without replaying commits or their hooks.
        git("config", "--local", "reftable.lockTimeout", "5000")
    for key, value in DEFAULT_PROJECT_GIT_IDENTITY:
        git("config", "--local", key, value)
    git("config", "--local", "core.autocrlf", "false")
    git("config", "--local", "commit.gpgsign", "false")
    info = Path(native_path(workspace)) / ".git" / "info"
    info.mkdir(exist_ok=True)
    excludes = "/.worktrees/\n"
    if empty:
        excludes += "/forchat-input/\n/.forchat-backups/\n/.forchat-sandbox-tmp/\n/.screenshots/\n/node_modules/\n"
    (info / "exclude").write_text(excludes, encoding="utf-8")
    # A frozen file's hash must still match after checking it out into a slice.
    if not empty:
        (info / "attributes").write_text("* -text -filter -working-tree-encoding -ident\n", encoding="utf-8")
        git("add", "--force", "--", ".")
    git("commit", "--quiet", "--allow-empty", "-m", FROZEN_INPUT_SUBJECT)


def tracked_file_backup(workspace: Path, backup: Path) -> bool:
    """A tool backup must correspond to an ordinary tracked file in the original checkout."""
    if backup.parts[:1] != (".forchat-backups",) or ".." in backup.parts:
        return False
    source = backup.relative_to(".forchat-backups")
    if ordinary_project_file(workspace, backup) is None or ordinary_project_file(workspace, source) is None:
        return False
    source = workspace / source
    repo = next((parent for parent in source.parents
                 if parent.is_relative_to(workspace) and (parent / ".git").exists()), None)
    return repo is not None and not git_at(repo, "--literal-pathspecs", "ls-files", "--error-unmatch", "--",
                                           source.relative_to(repo).as_posix(), timeout=10).returncode


def _valid_screenshot(checkout: Path, path: Path) -> bool:
    with open_resolved_file(lambda: ordinary_project_file(checkout, path)) as (_, stream, _):
        return valid_png(stream)


def _untracked_run_file(checkout: Path, path: Path, handoff: dict[str, str]) -> bool:
    if path.anchor or not path.parts or ".." in path.parts:
        return False
    try:
        if path.parts[0] == ".forchat-backups":
            return tracked_file_backup(checkout, path)
        if path.parts[0] == "forchat-input" or path.as_posix() in handoff:
            name = path.as_posix()
            return (name in handoff and ordinary_project_file(checkout, path) is not None
                    and file_fingerprints(checkout, [name]) == {name: handoff[name]})
        return (path.parts[0] == ".screenshots" and path.suffix.lower() == ".png"
                and ".worktrees" not in path.parts and not protected_path_problem(path)
                and _valid_screenshot(checkout, path))
    except (OSError, ValueError):
        return False


@dataclass(frozen=True)
class GitWorktreeFactory:
    repo: Path
    target_root: Path
    handoff_files: tuple[tuple[str, str], ...] = ()

    def verified_handoff(self, path: Path) -> bool:
        """Only an unchanged input from this run can stand in for a file in Git."""
        return path.parts[:1] == ("forchat-input",) and _untracked_run_file(
            self.repo, path, dict(self.handoff_files))

    def execution_binding(self) -> dict[str, str]:
        return {"repo": str(self.repo.resolve()), "target_root": str(self.target_root.resolve())}

    def _common_directory(self) -> Path:
        source = _git_directory(self.repo)
        common = source / "commondir"
        if common.is_file():
            return (source / os.fsdecode(common.read_bytes().rstrip(b"\r\n"))).resolve(strict=True)
        return source

    def ref_change_hint(self, branch: str) -> tuple:
        """Only a wakeup hint. The checked out branch and commit are verified by Git."""
        common = self._common_directory()
        tables = common / "reftable" / "tables.list"
        paths = [tables] if tables.is_file() else [common/"refs"/"heads"/branch, common/"packed-refs"]
        return tuple((s.st_mtime_ns, s.st_size, s.st_ino) if p.is_file() and (s := p.stat()) else None
                     for p in paths)

    def __call__(self, worker_id: str, *, ref: str = "HEAD") -> "GitWorktree":
        target = self.target_root / worker_id
        if not target.exists():
            return GitWorktree.create(self.repo, target, ref)
        # git may have completed before the workspace binding was journalled.
        self.validate_bound(worker_id, target)
        if self.revision(target) != self.revision(self.repo, ref):
            raise RuntimeError("existing worker worktree does not match its dispatch commit")
        status = git_at(target, "status", "--porcelain=v1", "--untracked-files=all", timeout=30)
        if status.returncode or status.stdout:
            raise RuntimeError("unbound worker worktree is not clean")
        return GitWorktree(self.repo, target.resolve())

    def validate_bound(self, worker_id: str, checkout: Path) -> None:
        marker = checkout / ".git"
        if checkout.resolve() != (self.target_root / worker_id).resolve() or not marker.is_file():
            raise RuntimeError(f"worker worktree binding is missing: {checkout}")
        source = self._common_directory()
        linked = _git_directory(checkout)
        if linked.parent != source / "worktrees" or not (linked / "HEAD").is_file():
            raise RuntimeError(f"worker worktree belongs to a different repository: {checkout}")
        back = os.fsdecode((linked / "gitdir").read_bytes().rstrip(b"\r\n"))
        if (linked / back).resolve(strict=True) != marker.resolve(strict=True):
            raise RuntimeError(f"worker worktree registration no longer matches: {checkout}")

    def ensure_slice(self, checkout: Path, origin: Path, *, base: str | None = None):
        relative = checkout.relative_to(self.target_root)
        if not checkout.exists() or (checkout.is_dir() and checkout.resolve() == checkout.absolute()
                                     and not any(checkout.iterdir())):
            key = sha256(os.fsencode(checkout)).hexdigest()[:20]
            GitWorktree.create(self.repo, checkout, base or self.revision(origin), branch=f"forchat/{key}")
        self.validate_bound(str(relative), checkout)

    def available_slice(self, requested: Path, origin: Path, retained=None, *, base: str | None = None) -> Path:
        """Preserve abandoned checkouts and branches; allocate a sibling on divergence."""
        checkout = requested
        index = 0
        while True:
            key = sha256(os.fsencode(checkout)).hexdigest()[:20]
            entry: dict = {"checkout": checkout.relative_to(self.repo).as_posix()} if checkout.is_relative_to(self.repo) else {"checkout": str(checkout)}
            if checkout.exists() or checkout.is_symlink():
                base = base or self.revision(origin)
                try:
                    self.validate_bound(str(checkout.relative_to(self.target_root)), checkout)
                except (OSError, RuntimeError, ValueError):
                    pass
                else:
                    head, branch = self.position(checkout)
                    state = git_at(checkout, "status", "--porcelain=v1", "--untracked-files=normal", timeout=30)
                    if branch == f"forchat/{key}" and head == base and state.returncode == 0 and not state.stdout:
                        return checkout
                    entry.update(branch=branch, head=head, dirty=bool(state.returncode or state.stdout))
            else:
                ref = f"refs/heads/forchat/{key}"
                probe = git_at(self.repo, "show-ref", "--verify", "--quiet", ref, timeout=30)
                if probe.returncode == 1:
                    return checkout
                if probe.returncode:
                    raise RuntimeError(probe.stderr or "cannot inspect existing slice branch")
                entry.update(branch=ref, head=self.revision(self.repo, ref))
                # Even a matching orphan may still be checked out at another path.
            if retained is not None:
                retained.append(entry)
            index += 1
            base = base or self.revision(origin)
            checkout = requested.with_name(f"{requested.name}-{base[:12]}-{index}")

    def evidence_exclusions(self, workspace: Path) -> tuple[set[Path], Path | None]:
        """Identify Git machinery belonging to this run inside the candidate workspace."""
        excluded: set[Path] = set()
        target = self.target_root.absolute()
        try:
            workspace = workspace.resolve(strict=True)
            marker = workspace / ".git"
            if marker.resolve(strict=True) != marker:
                return excluded, None
            if workspace != self.repo.resolve(strict=True):
                self.validate_bound(workspace.name, workspace)
                return {marker}, None
            # For shared project runs the host initialized a real repository here.
            if not marker.is_dir():
                return excluded, None
            self.revision(workspace)
            excluded.add(marker)
            if target.parent != workspace or not target.is_dir() or target.resolve(strict=True) != target:
                return excluded, None
            for child in target.iterdir():
                try:
                    if child.resolve(strict=True) != child or (child / ".git").resolve(strict=True) != child / ".git":
                        continue
                    self.validate_bound(child.name, child)
                except (OSError, RuntimeError, ValueError):
                    continue
                excluded.add(child)
        except (OSError, RuntimeError, ValueError, SubprocessError):
            return excluded, None
        return excluded, target

    def _require_clean_checkout(self, checkout: Path, *, merge_target: bool = False, retained=None,
                                tracked_only: bool = False) -> None:
        role = "合并目标" if merge_target else "来源切片"
        location = checkout.relative_to(self.repo).as_posix() if checkout.is_relative_to(self.repo) else checkout.name
        mode = "--untracked-files=no" if tracked_only else "--untracked-files=all"
        status = git_at(checkout, "status", "--porcelain", "-z", mode, timeout=30)
        if status.returncode:
            raise ValueError(f"无法核对{role} {location} 的工作树状态。")
        handoff = dict(self.handoff_files) if checkout == self.repo else {}
        if merge_target and checkout == self.repo and retained:
            handoff.update(retained)
        for record in filter(None, status.stdout.split("\0")):
            path = Path(record[3:])
            if record.startswith("?? ") and _untracked_run_file(checkout, path, handoff):
                continue
            if record.startswith("?? ") and (path.parent == Path(".worktrees") or
                                             (checkout / path).parent == self.target_root):
                nested = checkout / path
                if (nested / ".git").is_file():
                    self.validate_bound(str(nested.relative_to(self.target_root)), nested)
                    continue
            hint = ("请保留目标目录中的变更，核对本层构建或检查是否改写了候选。无需让来源切片重复提交。"
                    if merge_target else "请原负责人核对该文件，只提交本次交付所需的修改。")
            raise ValueError(f"{role} {location} 有未提交的变更 {path.as_posix()!r}（{record[:2].strip()}）。{hint}")

    def delivery_revision(self, checkout: Path, outputs: list[str], *, tracked_only: bool = False,
                          verified_inputs=None) -> str:
        self._require_clean_checkout(checkout, tracked_only=tracked_only)
        revision = self.revision(checkout)
        if outputs:
            result = git_at(checkout, "--literal-pathspecs", "ls-files", "--error-unmatch", "-z", "--", *outputs, timeout=30)
            if result.returncode:
                tracked = set(result.stdout.split("\0"))
                missing = [str(p) for p in outputs if Path(p).as_posix() not in tracked]
                if (result.returncode == 1 and verified_inputs and missing
                        and verified_inputs(revision, missing)):
                    return revision
                detail = "、".join(missing[:8])[:500] if result.returncode == 1 else "无法读取 Git 文件记录"
                raise ValueError(f"切片要求交付的文件未全部进入 Git 提交。待核对文件：{detail}。"
                                 "按路径提交实际产品、固定测试和基准。仅自测的包清单和类型配置留在本树，"
                                 "不要把它们声明为产品或交付物。临时探针放本树 .evidence/，不要强制提交。")
        return revision

    def prepare_merge(self, checkout: Path, current: str, source: str, base: str, *, retained=None) -> tuple[str, list[str]]:
        """Prepare immutable objects only. A conflict never touches the index or working files."""
        metadata = _git_directory(checkout)
        if any((metadata / marker).exists() for marker in (
                "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")):
            raise ValueError("目标工作树已有进行中的 Git 操作。")
        self._require_clean_checkout(checkout, merge_target=True, retained=retained)
        # The caller has already proven source descends from the dispatch base.
        fast_forward = current == base or self.contains(current, source, checkout)
        tree = source
        if not fast_forward:
            preview = git_at(checkout, "merge-tree", "--write-tree", "--name-only",
                             "-z", "--no-messages", current, source, timeout=30)
            tree, *conflicts = preview.stdout.rstrip("\0").split("\0")
            if preview.returncode == 1 and conflicts:
                raise ValueError("合并冲突，目标工作树未修改：" + "、".join(conflicts)[:500])
            if preview.returncode or len(tree) != len(current) or not tree.isalnum():
                raise ValueError("无法预演合并：" + preview.stderr[-500:])
        changes = git_at(checkout, "diff-tree", "-r", "--raw", "-z",
                         "--no-ext-diff", "--no-renames", current, tree, "--", timeout=30)
        if changes.returncode:
            raise ValueError("无法核对合并路径：" + changes.stderr[-500:])
        entries = changes.stdout.rstrip("\0").split("\0") if changes.stdout else []
        paths = []
        if len(entries) % 2:
            raise ValueError("无法核对合并路径。")
        for change, name in zip(entries[::2], entries[1::2]):
            parts = change.removeprefix(":").split()
            path = checkout / name
            if (len(parts) != 5 or not set(parts[:2]) <= {"100644", "100755", "000000"}
                    or "\ufffd" in name or ":" in name or "\\" in name or ".." in Path(name).parts
                    or not path.is_relative_to(checkout) or path.resolve() != path
                    or {part.casefold() for part in Path(name).parts} & {".worktrees", "forchat-input"}
                    or protected_path_problem(path)):
                raise ValueError(f"合并包含受保护路径或非普通文件：{name}")
            if parts[0] == "000000" and (path.exists() or path.is_symlink()):
                raise ValueError(f"合并将覆盖目标已有文件：{name}")
            paths.append(name)
        if fast_forward:
            return source, paths
        identity = [arg for key, value in DEFAULT_PROJECT_GIT_IDENTITY for arg in ("-c", f"{key}={value}")]
        commit = git_at(checkout, *identity, "commit-tree", tree, "-p", current,
                        "-p", source, "-m", f"Merge ForChat delivery {source}", timeout=30)
        if commit.returncode or len(commit.stdout.strip()) != len(current) or not commit.stdout.strip().isalnum():
            raise ValueError("无法生成合并提交：" + commit.stderr[-500:])
        return commit.stdout.strip(), paths

    def integrated(self, commit: str, checkout: Path | None = None) -> bool:
        return self.contains(commit, "HEAD", checkout)

    def merged_positions(self, target: str) -> dict[Path, tuple[str, str]]:
        """Query only currently checked-out branches reachable from an immutable commit."""
        result = git_at(self.repo, "-c", "core.quotepath=false", "for-each-ref",
                        f"--merged={target}", "--format=%(objectname)%00%(refname:strip=2)%00%(worktreepath)",
                        "refs/heads/", timeout=30)
        if result.returncode:
            return {}  # Older Git can still check individual worktrees.
        positions = {}
        for row in result.stdout.splitlines():
            fields = row.split("\0")
            if len(fields) == 3 and fields[2] and "\ufffd" not in fields[2]:
                head, branch, path = fields
                positions[Path(path)] = (head, branch)
        return positions

    def contains(self, commit: str, ref: str, checkout: Path | None = None) -> bool:
        proc = git_at(checkout or self.repo, "merge-base", "--is-ancestor", commit, ref, timeout=30)
        if proc.returncode not in (0, 1):
            raise RuntimeError(proc.stderr or "cannot verify Git ancestry")
        return proc.returncode == 0

    @staticmethod
    def input_inventory(workspace):
        tracked = tracked_files_at(workspace, "HEAD")
        changed = git_at(workspace,"diff","--no-ext-diff","--name-only","-z","HEAD","--",timeout=30)
        if changed.returncode:
            raise RuntimeError(changed.stderr or "cannot verify dispatch source files")
        return tracked, set(changed.stdout.split("\0")) - {""}

    @staticmethod
    def commit_paths(workspace: Path, commit: str, *, base: str | None = None, since_fork=False) -> set[str]:
        args = ("diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", commit) if base is None else (
            "diff", *(("--merge-base",) if since_fork else ()),
            "--no-ext-diff", "--no-renames", "--diff-filter=AM", "--name-only", "-z", base, commit, "--")
        result = git_at(workspace, *args, timeout=30)
        if result.returncode:
            raise ValueError(result.stderr)
        return set(result.stdout.rstrip("\0").split("\0"))

    @staticmethod
    def position(workspace):
        result = git_at(workspace, "rev-parse", "HEAD", "--abbrev-ref", "HEAD", timeout=30)
        values = result.stdout.splitlines()
        if result.returncode or len(values) != 2:
            raise RuntimeError(result.stderr or "cannot resolve dispatch HEAD and branch")
        return values

    @staticmethod
    def branch(workspace: Path) -> str:
        proc = git_at(workspace, "rev-parse", "--abbrev-ref", "HEAD", timeout=30)
        if proc.returncode:
            raise RuntimeError(proc.stderr or "cannot resolve workspace branch")
        return proc.stdout.strip()

    @staticmethod
    def revision(workspace: Path, ref: str = "HEAD") -> str:
        proc = git_at(workspace, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}", timeout=30)
        if proc.returncode:
            raise RuntimeError((proc.stderr or proc.stdout or "cannot resolve workspace HEAD")[-800:])
        return proc.stdout.strip()


@dataclass
class GitWorktree:
    repo: Path
    path: Path

    @classmethod
    def create(cls, repo: Path | str, path: Path | str, ref: str = "HEAD", *, branch: str = "") -> "GitWorktree":
        repo = Path(repo).resolve()
        target = Path(path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = ["-b", branch] if branch else ["--detach"]
        if branch and git_at(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", timeout=30).returncode == 0:
            if GitWorktreeFactory.revision(repo, f"refs/heads/{branch}") != GitWorktreeFactory.revision(repo, ref):
                raise RuntimeError(f"existing slice branch does not match its dispatch commit: {branch}")
            mode, ref = [], branch
        destination = str(target.relative_to(repo)) if target.is_relative_to(repo) else str(target)
        proc = git_at(repo, "worktree", "add", *mode, destination, ref, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "git worktree add failed")[-800:])
        return cls(repo=repo, path=target)

    def remove(self, *, force: bool = True) -> None:
        if not self.path.exists():
            return
        cmd = ["worktree", "remove"]
        if force:
            cmd.append("--force")
        cmd.append(str(self.path))
        try:
            proc = git_at(self.repo, *cmd, timeout=60)
        except Exception:
            proc = None
        if proc is None or proc.returncode != 0:
            shutil.rmtree(self.path, ignore_errors=True)
