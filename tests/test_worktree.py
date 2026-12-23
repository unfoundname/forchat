"""Git worktree lifecycle self-check."""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import subproc
from forchat.primitives import EventLog, Runtime, WorkflowDef
from forchat.primitives.workspace import RunWorkspace
from forchat.providers import FakeProvider, tool_chunks
from forchat.server import RunManager
from forchat.worktree import GitWorktree


def _git(cwd: Path, *args: str) -> None:
    proc = subproc.run(["git", *args], cwd=cwd, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)


def test_worktree_create_remove() -> None:
    if shutil.which("git") is None:
        return
    base = tmpdir()
    repo = base / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "tracked.txt").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-q", "-m", "init")

    path = base / "worktree"
    tree = GitWorktree.create(repo, path)
    try:
        assert (path / "tracked.txt").read_text(encoding="utf-8") == "hello\n"
    finally:
        tree.remove()
    assert not path.exists()


def test_git_tool_keeps_spaced_paths_and_commit_messages() -> None:
    if shutil.which("git") is None:
        return
    from forchat import registry
    from forchat.isolation import workspace_scope
    from forchat.policy import Policy
    from forchat.tools.git import git  # noqa: F401

    root = tmpdir()
    cwd = "feature checkout"
    repo = root / cwd
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "commit.gpgsign", "false")
    filename = "release notes.txt"
    (repo / filename).write_text("hello\n", encoding="utf-8")
    subject = "feat(notes): include active entries"
    policy = Policy(root)
    with workspace_scope(root):
        for args in (f'add -- "./{filename}"', json.dumps(["add", "--", filename]), ["commit", "-m", subject]):
            raw = json.dumps({"cwd": cwd, "args": args})
            assert policy.check("git", raw, [cwd]) is None
            result = registry.execute("git", raw)
            assert not result.startswith(("错误：", "[exit code")), result
    result = subproc.run(["git", "log", "-1", "--format=%s", "--name-only"], cwd=repo, timeout=10)
    assert result.returncode == 0 and result.stdout.splitlines() == [subject, "", filename]


def test_git_tool_uses_only_a_repository_inside_its_bound_workspace(tmp_path, monkeypatch) -> None:
    from forchat.isolation import workspace_scope
    from forchat.tools.git import git

    host = tmp_path / "host"
    scope = host / "runs" / "workspace"
    source = scope / "source"
    source.mkdir(parents=True)
    for folder in (host, source):
        _git(folder, "init", "-q")
        _git(folder, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
             "commit", "--allow-empty", "-q", "-m", folder.name)
    monkeypatch.setenv("GIT_DIR", str(host / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(host))
    with workspace_scope(scope):
        assert git(["branch", "should-not-exist"]).startswith("错误：")
        assert "source" == git(["log", "-1", "--format=%s"], cwd="source")
        result = git(["worktree", "add", "--detach", "../slice", "HEAD"], cwd="source")
        assert not result.startswith(("错误：", "[exit code")), result
        nested = scope / "slice" / "nested"
        nested.mkdir()
        (nested / "edited.txt").write_text("new", encoding="utf-8")
        assert git(["add", "--", "edited.txt"], cwd="slice/nested") == "（无输出）"
        assert git(["diff", "--cached", "--name-only"], cwd="slice") == "nested/edited.txt"
        assert git(["diff", "--cached", "--name-only"], cwd="source") == "（无输出）"
    assert not (host / ".git/refs/heads/should-not-exist").exists()
    assert not (host / ".git/worktrees").exists()


def test_manager_creates_worker_worktree() -> None:
    if shutil.which("git") is None:
        return
    base = tmpdir()
    repo = base / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "tracked.txt").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-q", "-m", "init")

    root = Path(__file__).resolve().parents[1]
    manager = RunManager(
        runs_root=base / "runs",
        workflows_root=root / "examples" / "workflows",
        project_root=repo,
        use_worktrees=True,
        provider_factory=lambda: FakeProvider(
            lambda messages: tool_chunks([("report", {"verdict": "PASS", "summary": "ok"})])
        ),
    )
    started = manager.start("minimal", "worktree test")
    deadline = time.time() + 10
    while time.time() < deadline:
        if manager.status(started["id"])["status"] == "done":
            break
        time.sleep(0.05)
    else:
        raise AssertionError(manager.status(started["id"]))
    events = EventLog(Path(started["run_dir"])).read()
    paths = [event["path"] for event in events if event.get("type") == "worker_worktree"]
    assert paths, "worker_worktree event missing"
    assert all(Path(path).is_dir() for path in paths), paths
    assert (repo / "tracked.txt").read_text(encoding="utf-8") == "hello\n"


def test_missing_git_source_fails_before_model_execution(tmp_path, monkeypatch) -> None:
    host = tmp_path / "host"
    host.mkdir()
    _git(host, "init", "-q")
    _git(host, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
         "commit", "--allow-empty", "-q", "-m", "host commit")
    source = host / "not-a-repository"
    source.mkdir()
    monkeypatch.setenv("GIT_DIR", str(host / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(host))
    workspace = RunWorkspace.at(tmp_path / "workspace")
    definition = WorkflowDef.from_dict({
        "name": "worktree-failure", "entry": "root",
        "workers": {"root": {"role": "run", "tools": ["report"]}},
    }, tmp_path)
    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "ok"})])])
    runtime = Runtime(definition, provider, tmp_path / "run", workspace=workspace,
                      worktree_factory=lambda wid: GitWorktree.create(source, tmp_path / "trees" / wid))
    root = runtime.start("verify workspace")
    assert provider.calls == 0
    assert root.status == "failed" and root.report.verdict == "FAIL"
    assert not root.workspace_path and not workspace.workers
    assert runtime.log.query(type="worker_worktree_failed", worker_id=root.id)
    assert runtime.log.query(type="run_finished")[-1]["status"] == "failed"
    assert not (host / ".git/worktrees").exists()


def test_failed_child_checkout_is_reported_before_remote_dispatch(tmp_path) -> None:
    workspace = RunWorkspace.at(tmp_path / "workspace")
    definition = WorkflowDef.from_dict({
        "name": "worktree-failure", "entry": "lead",
        "workers": {"lead": {"role": "coordinate", "can_spawn": ["child"], "tools": ["spawn", "report"]},
                    "child": {"role": "execute", "tools": ["report"]}},
    }, tmp_path)
    remote_calls = []
    runtime = Runtime(definition, FakeProvider([]), tmp_path / "run", workspace=workspace,
                      worktree_factory=lambda wid: tmp_path / "missing-checkout",
                      remote_executor=lambda *args: remote_calls.append(args))
    root = runtime._create_worker("lead", "coordinate", None, 0)
    child = runtime._create_worker("child", "execute", root, 1)
    try:
        runtime._submit(child)
        runtime._futures[child.id].result(timeout=10)
        assert not remote_calls and not workspace.workers
        assert child.status == "failed" and child.report.verdict == "FAIL"
        assert "missing-checkout" in child.report.summary
        assert not runtime.log.query(type="workspace_worker", worker_id=child.id)
        assert runtime.log.query(type="worker_done", worker_id=child.id)[-1]["reason"] == "workspace_unavailable"
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_resume_requires_original_checkout_even_if_its_directory_exists(tmp_path, monkeypatch) -> None:
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    repo = tmp_path / "source"
    repo.mkdir()
    initialize_snapshot_repository(repo)
    factory = GitWorktreeFactory(repo, tmp_path / "trees")
    definition = WorkflowDef.from_dict({
        "name": "verify-resume", "entry": "root",
        "workers": {"root": {"role": "run", "tools": ["report"]}},
    }, tmp_path)
    answer = tool_chunks([("report", {"verdict": "PASS", "summary": "ok"})])
    first = Runtime(definition, FakeProvider([answer]), tmp_path / "run", worktree_factory=factory)
    result = first.start("first delivery")
    assert result.status == "done"
    checkout = Path(result.workspace_path)
    (checkout / ".git").unlink()
    assert checkout.is_dir()
    provider = FakeProvider([answer])
    resumed = Runtime(definition, provider, tmp_path / "run", worktree_factory=factory)
    open_phase = resumed._open_continuation
    phases = []

    def open_once(*args, **kwargs):
        assert not phases, "workspace failures must end automatic repair"
        phases.append(True)
        return open_phase(*args, **kwargs)

    monkeypatch.setattr(resumed, "_open_continuation", open_once)
    result = resumed.auto_resume("next delivery", until_complete=True)
    assert result.status == "failed" and result.report.verdict == "FAIL"
    assert provider.calls == 0 and phases == [True]
    assert resumed.log.query(type="worker_done")[-1]["reason"] == "workspace_unavailable"


def test_unjournalled_git_checkout_recovered_only_for_the_assigned_revision(tmp_path) -> None:
    import pytest

    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    repo, other = tmp_path / "source", tmp_path / "other"
    for source in (repo, other):
        source.mkdir()
        (source / "seed.txt").write_text(source.name, encoding="utf-8")
        initialize_snapshot_repository(source)
    factory = GitWorktreeFactory(repo, tmp_path / "trees")
    wid = "n002-leaf"
    target = factory.target_root / wid
    GitWorktree.create(repo, target)
    initial = factory.revision(repo)
    # Fresh process sees the checkout on disk, but no persisted path binding yet.
    assert factory(wid).path == target
    _git(repo, "commit", "--allow-empty", "-qm", "next baseline")
    assert factory(wid, ref=initial).path == target
    with pytest.raises(RuntimeError, match="dispatch commit"):
        factory(wid)
    (target / "unclaimed.txt").write_text("retain", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not clean"):
        factory(wid, ref=initial)
    assert (target / "unclaimed.txt").is_file()
    foreign = "n003-leaf"
    GitWorktree.create(other, factory.target_root / foreign)
    with pytest.raises(RuntimeError, match="different repository"):
        factory(foreign)


def test_evidence_excludes_only_own_git_metadata_and_registered_slices(tmp_path) -> None:
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    repo, foreign = tmp_path / "project", tmp_path / "foreign"
    for folder in (repo, foreign):
        folder.mkdir()
        initialize_snapshot_repository(folder)
    slices = repo / ".worktrees"
    factory = GitWorktreeFactory(repo, slices)
    own = factory("owned").path
    foreign_slice = GitWorktree.create(foreign, slices / "foreign-slice").path
    (slices / "keep.txt").write_text("source", encoding="utf-8")
    invalid = slices / "not-registered"
    invalid.mkdir()
    # Copying another checkout's marker does not register a second checkout.
    (invalid / ".git").write_bytes((own / ".git").read_bytes())
    assert factory.evidence_exclusions(repo) == ({repo / ".git", own}, slices)
    assert factory.evidence_exclusions(own) == ({own / ".git"}, None)
    assert factory.evidence_exclusions(foreign_slice) == (set(), None)
    assert factory.evidence_exclusions(invalid) == (set(), None)

    ordinary = tmp_path / "ordinary"
    (ordinary / ".git").mkdir(parents=True)
    (ordinary / ".git" / "source.txt").write_text("include me", encoding="utf-8")
    plain = GitWorktreeFactory(ordinary, ordinary / ".worktrees")
    assert plain.evidence_exclusions(ordinary) == (set(), None)


def test_fork_uses_parents_dispatch_commit_after_queue_and_recovery(tmp_path, monkeypatch):
    from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
    from forchat.worktree import GitWorktreeFactory

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "source.txt").write_text("seed", encoding="utf-8")
    _git(repo, "add", "source.txt")
    _git(repo, "commit", "-qm", "seed")
    workspace = RunWorkspace.at(tmp_path / "run" / "workspace")
    factory = GitWorktreeFactory(repo, workspace.root / "worktrees")
    workflow = WorkflowDef.from_dict({
        "name": "fork-test", "entry": "root", "workers": {
            "root": {"role": "parent", "can_spawn": ["leaf"], "tools": ["spawn", "report"]},
            "leaf": {"role": "child", "tools": ["report"]},
        },
    }, tmp_path)

    def runtime():
        return Runtime(workflow, FakeProvider([]), tmp_path / "run", workspace=workspace,
                       worktree_factory=factory)

    first = runtime()
    parent = first._create_worker("root", "dispatch", None, 0)
    parent_path = first._bind_worker_workspace(parent)
    (parent_path / "source.txt").write_text("approved", encoding="utf-8")
    _git(parent_path, "commit", "-qam", "approved")
    approved = factory.revision(parent_path)
    (parent_path / "private-draft.txt").write_text("not committed", encoding="utf-8")
    monkeypatch.setattr(first, "_submit", lambda child: None)
    try:
        for task, fork in (("take over", True), ("independent", False)):
            result = first._tool_spawn(parent, workflow.workers["root"],
                                       {"template": "leaf", "task": task, "fork_context": fork})
            assert "错误" not in result, result
        (parent_path / "source.txt").write_text("later", encoding="utf-8")
        _git(parent_path, "commit", "-qam", "later")
        created = first.log.query(type="worker_created", worker_id="n002-leaf")
        assert created[0]["worktree_ref"] == approved
    finally:
        first.scheduler.shutdown()
        first.log.close()

    resumed = runtime()
    try:
        fork_path = resumed._bind_worker_workspace(resumed.workers["n002-leaf"])
        original_path = resumed._bind_worker_workspace(resumed.workers["n003-leaf"])
        assert factory.revision(fork_path) == approved
        assert (fork_path / "source.txt").read_text(encoding="utf-8") == "approved"
        assert not (fork_path / "private-draft.txt").exists()
        assert (original_path / "source.txt").read_text(encoding="utf-8") == "seed"
    finally:
        resumed.scheduler.shutdown()
        resumed.log.close()


def main() -> int:
    return run("Worktree 自检", [
        ("创建/清理 git worktree", test_worktree_create_remove),
        ("git 保留含空格的路径和提交消息", test_git_tool_keeps_spaced_paths_and_commit_messages),
        ("RunManager 自动 worker worktree", test_manager_creates_worker_worktree),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
