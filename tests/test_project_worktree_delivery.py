"""Exercise an isolated Heavy delivery through the desktop project task entry point."""
import json
import shutil
import time
from pathlib import Path

import pytest

from forchat import subproc
from forchat.primitives import EventLog
from forchat.project_tasks import ProjectTasks
from forchat.project_working_directory import resolve_snapshot_workspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def git(path, *args):
    result = subproc.run(["git", *args], cwd=path, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def init_repo(path, filename):
    git(path, "init", "-q")
    git(path, "add", "--", filename)
    git(path, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid",
        "commit", "-qm", "initial version")


def test_live_shared_project_conflict_needs_integration_commit(tmp_path):
    from types import SimpleNamespace

    from forchat.project_working_directory import live_worktree_factory
    from forchat.workflows.slice_delivery import slice_binding

    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "api.ts").write_text("export const endpoints = []\n", encoding="utf8")
    init_repo(repo, "api.ts")
    git(repo, "config", "user.name", "QA")
    git(repo, "config", "user.email", "qa@example.invalid")
    factory = live_worktree_factory(repo, tmp_path / "run", shared=True, enabled=True)
    runtime = SimpleNamespace(worktree_factory=factory)
    role = SimpleNamespace(implementation_worktree=True)
    commits = []
    for name in ("chat", "contacts"):
        checkout = factory.target_root / name
        git(repo, "worktree", "add", "-b", name, str(checkout), "HEAD")
        binding = slice_binding(runtime, role, repo, [str(checkout.relative_to(repo))], {})
        assert binding["slice_base"] == factory.revision(repo)
        (checkout / "api.ts").write_text(f"export const endpoints = ['{name}']\n", encoding="utf8")
        git(checkout, "commit", "-am", name)
        commits.append(factory.delivery_revision(checkout, ["api.ts"]))
    git(repo, "merge", "--ff-only", commits[0])
    conflict = subproc.run(["git", "merge", "--no-edit", commits[1]], cwd=repo, timeout=30)
    assert conflict.returncode and git(repo, "diff", "--name-only", "--diff-filter=U") == "api.ts"
    assert not factory.integrated(commits[1])
    (repo / "api.ts").write_text("export const endpoints = ['chat', 'contacts']\n", encoding="utf8")
    git(repo, "add", "--", "api.ts")
    git(repo, "commit", "-m", "Integrate both endpoints")
    assert all(factory.integrated(commit) for commit in commits)


def git_state(path, *, checkout=None):
    status = ["status", "--porcelain", "--untracked-files=all"]
    if checkout is not None:
        # Only this run's nested repository is expected to appear in the source directory.
        status.extend(["--", ".", f":(exclude){checkout.relative_to(path).as_posix()}"])
    return [git(path, *args) for args in (
        ["rev-parse", "HEAD"], ["show-ref", "--heads"], ["ls-files", "--stage"], status,
        ["worktree", "list", "--porcelain"],
    )]


def test_slice_reuses_interrupted_branch_only_at_dispatch_commit(tmp_path):
    from forchat.worktree import GitWorktree
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "file").write_text("base", encoding="utf8")
    init_repo(repo, "file")
    git(repo, "branch", "forchat/slice")
    checkout = repo / ".worktrees" / "slice"
    checkout.mkdir(parents=True)
    GitWorktree.create(repo, checkout, branch="forchat/slice")
    assert git(checkout, "branch", "--show-current") == "forchat/slice"
    git(checkout, "-c", "user.name=QA", "-c", "user.email=q@example.org", "commit", "--allow-empty", "-m", "progress")
    with pytest.raises(RuntimeError, match="dispatch commit"):
        GitWorktree.create(repo, repo / ".worktrees" / "other", branch="forchat/slice")


def test_coordinator_merges_nested_worker_before_signing(tmp_path):
    from types import SimpleNamespace as Record

    from forchat.project_working_directory import live_worktree_factory
    from forchat.workflows.slice_delivery import delivery_proof, slice_binding

    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "api.ts").write_text("base", encoding="utf8")
    init_repo(repo, "api.ts")
    factory = live_worktree_factory(repo, tmp_path / "run", True, True)
    runtime = Record(worktree_factory=factory, workspace=Record(root=repo), workers={})
    role = Record(implementation_worktree=True)
    lead = factory.target_root / "lead"
    leaf = lead / ".worktrees" / "leaf"
    for name, tree, origin in [("lead", lead, repo), ("leaf", leaf, lead)]:
        parent_tree = None if origin == repo else str(origin.relative_to(repo))
        binding = slice_binding(runtime, role, repo, [str(tree.relative_to(repo))], {}, parent_tree)
        assert git(tree, "branch", "--show-current").startswith("forchat/")
        runtime.workers[name] = Record(id=name, parent_id="root" if name=="lead" else "lead",
                                       dispatch_preflight=binding, report=None)
    (leaf / "api.ts").write_text("updated", encoding="utf8")
    git(leaf, "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", "commit", "-am", "change")
    revision, error = delivery_proof(runtime, runtime.workers["leaf"])
    assert revision and not error
    runtime.workers["leaf"].report = Record(source_commit=revision)
    assert "尚未进入" in delivery_proof(runtime, runtime.workers["lead"])[1]
    git(lead, "merge", "--ff-only", revision)
    assert delivery_proof(runtime, runtime.workers["lead"]) == (revision, "")
    assert not factory.integrated(revision)


def test_file_repair_paths_follow_the_recipient_registered_worktree(tmp_path):
    from types import SimpleNamespace as Record

    from forchat.workflows.runtime_mailbox import MailboxMixin
    from forchat.worktree import GitWorktreeFactory

    repo = tmp_path / "project"
    repo.mkdir()
    file = "src/renderer/src/pages/chat/index.tsx"
    (repo / file).parent.mkdir(parents=True)
    (repo / file).write_text("base", encoding="utf8")
    init_repo(repo, file)
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    checkout = ".worktrees/chat"
    factory.ensure_slice(repo / checkout, repo)
    target = Record(id="n002-ui_page_lead", parent_id="n001-frontend_part", template="page",
                    scope=[checkout], delivery=1, report=None,
                    dispatch_preflight={"slice_checkout": checkout})
    parent = Record(id=target.parent_id, scope=[], parent_id=None)
    runtime = MailboxMixin()
    runtime.workspace = Record(root=repo)
    runtime.worktree_factory = factory
    runtime.workers = {item.id: item for item in (parent, target)}
    runtime.wf = Record(workers={"page": Record(tools=["edit_file"], require_check_receipt=False,
                                                command_scope=(), dispatch_acceptance=None)})
    runtime.external = {"edit_file": object()}
    authorised, dispatched = [], []
    runtime.guard = lambda name, args, scope: authorised.append((name, json.loads(args)["path"], scope))
    runtime.post_message = lambda *args, **kwargs: dispatched.append((args, kwargs)) is None

    def send(path):
        return runtime._tool_send_worker(parent, None, {
            "worker_id": target.id, "message": "Repair the existing page.",
            "write_paths": [path], "after_delivery": 1,
        })

    canonical = f"{checkout}/{file}"
    assert send(file).startswith("已发送")
    assert send(canonical).startswith("已发送")
    assert authorised == [("edit_file", canonical, [checkout])] * 2
    assert not send(f".worktrees/another/{file}").startswith("已发送")
    assert not send(f"../{file}").startswith("已发送")
    assert not send(str(repo / file)).startswith("已发送")
    runtime.wf.workers["page"].tools = ["read", "report"]
    assert not send(file).startswith("已发送")
    runtime.wf.workers["page"].tools = ["edit_file"]
    (repo / checkout / ".git").rename(repo / checkout / ".git.fixture-backup")
    assert not send(file).startswith("已发送")
    assert len(dispatched) == 2


def wait_for_run(manager, identity):
    # Each status() rebuilds the entire active run summary. Watch real journal
    # progress instead and keep the watchdog for a stalled run or stuck cleanup.
    journal = manager.runs_root / identity / "events.jsonl"
    progress, last_change = None, time.monotonic()
    while manager._queued_state(identity) in ("queued", "running"):
        try:
            current = journal.stat().st_size
        except FileNotFoundError:
            current = 0
        if current != progress:
            progress, last_change = current, time.monotonic()
        if time.monotonic() - last_change > 30:
            pytest.fail(f"Run made no progress for 30 seconds: {manager.status(identity)}")
        time.sleep(0.1)
    assert manager.status(identity)["status"] == "done"


def project_workflow(directory):
    directory.mkdir()
    child = {"role": "Change one assigned file.", "implementation_worktree": True,
             "tools": ["edit_file", "git", "report"]}
    (directory / "workflow.json").write_text(json.dumps({
        "name": "heavy", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Integrate branches into the reviewed candidate.",
                     "tools": ["git", "spawn", "spawn_batch", "report"],
                     "can_spawn": ["left", "right", "review"], "required_review": "review"},
            "left": child, "right": child,
            "review": {"role": "Verify the merged files.", "tools": ["run_checks", "report"]},
        },
    }), encoding="utf-8")
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["left.txt", "right.txt"]}
    passed = ("report", {"verdict": "PASS", "summary": "Done."})
    sides = ("left", "right")
    children = [{"template": side, "task": f"Update {side}.", "paths": [f".worktrees/{side}"]}
                for side in sides]
    rounds = {
        "lead": [
            tool_chunks([("git", {"args": ["worktree", "add", "-b", side, f".worktrees/{side}", "HEAD"]})])
            for side in sides
        ] + [
            tool_chunks([("spawn_batch", {"children": children, "wait": True})]),
            tool_chunks([passed]),  # Host refuses to sign the unmerged slice commits.
            tool_chunks([("git", {"args": ["merge", "--no-edit", side]}) for side in sides]),
            tool_chunks([("spawn", {"template": "review", "task": "Verify merged candidate.",
                                    "wait": True, "check_scope": scope})]),
            tool_chunks([passed]),
        ],
        "review": [tool_chunks([("run_checks", scope), ("report", {**passed[1], "include_check_receipt": True})])],
    }
    for side in sides:
        cwd = f".worktrees/{side}"
        rounds[side] = [
            tool_chunks([("edit_file", {"path": f"{cwd}/{side}.txt", "old_string": f"working {side}",
                                        "new_string": f"delivered {side}"})]),
            tool_chunks([("edit_file", {"path": f"{cwd}/shared.txt", "old_string": f"{side}-old",
                                        "new_string": f"{side}-new"})]),
            tool_chunks([passed]),  # Dirty checkout cannot be handed off as committed.
            tool_chunks([("git", {"cwd": cwd, "args": ["add", "--", f"{side}.txt", "shared.txt"]})]),
            tool_chunks([("git", {"cwd": cwd, "args": ["commit", "-m", f"Deliver {side}"]})]),
            tool_chunks([passed]),
        ]
    return TemplateResponder(rounds)


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is required for project branches")
@pytest.mark.parametrize("existing_repo", [True, False], ids=["dirty-user-repo", "ordinary-folder"])
def test_heavy_merges_two_branches_from_the_confirmed_seed(tmp_path, monkeypatch, existing_repo):
    monkeypatch.setenv("FORCHAT_PREFLIGHT_BALANCE", "0")
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    responder = project_workflow(workflows / "heavy")
    host = tmp_path / "host"
    host.mkdir()
    (host / "host-only.txt").write_text("host only", encoding="utf-8")
    init_repo(host, "host-only.txt")
    (host / "host-only.txt").write_text("uncommitted host edit", encoding="utf-8")
    source = tmp_path / "project"
    source.mkdir()
    if existing_repo:
        (source / "left.txt").write_text("previous commit", encoding="utf-8")
        init_repo(source, "left.txt")
    for side in ("left", "right"):
        (source / f"{side}.txt").write_text(f"working {side}", encoding="utf-8")
    original = b"\x00\xff\r\n\x00"
    (source / ".env").write_text("source-private", encoding="utf-8")
    (source / "verify.py").write_text(
        "from pathlib import Path\n"
        "for side in ('left', 'right'):\n"
        "    assert Path(side + '.txt').read_text() == 'delivered ' + side\n"
        f"assert Path('original.bin').read_bytes() == {original!r}\n"
        "assert not Path('.env').exists() and not Path('host-only.txt').exists()\n", encoding="utf-8",
    )
    source_files = {file.name: file.read_bytes() for file in source.iterdir() if file.is_file()}
    source_state = git_state(source) if existing_repo else None
    host_state = git_state(host)
    manager = RunManager(tmp_path / "runs", workflows, lambda: FakeProvider(responder),
                         project_root=host, external_tools_factory=build)
    sessions = SessionStore(tmp_path / "sessions")
    project = sessions.create_project("Delivery")
    tasks = ProjectTasks(manager, sessions)
    tasks.bind(project["id"], str(source))

    def prepare(seed):
        (seed / "original.bin").write_bytes(original)
        (seed / "shared.txt").write_text("left-old\n1\n2\n3\n4\n5\nright-old\n", encoding="utf8")
        return "Integrate both updates and preserve the original attachment."

    run = tasks.submit(project["id"], "Ship changes from the pinned initial snapshot",
                       workflow_id="heavy", prepare=prepare, expected_empty_base=True)
    wait_for_run(manager, run["id"])
    binding = tasks.binding(project["id"])
    assert binding["accepted_run_id"] == run["id"], binding
    snapshot, version = tasks.accepted_version(project["id"], run["id"])
    assert version["number"] == 1
    directory = Path(run["run_dir"])
    candidate = resolve_snapshot_workspace(directory)
    assert candidate == source / ".worktrees" / run["id"] / "workspace"
    archive = directory / "workspace"
    for name in ("left.txt", "right.txt", "shared.txt", "verify.py", "original.bin"):
        assert (candidate / name).read_bytes() == (archive / name).read_bytes() == (snapshot / name).read_bytes()
    assert (candidate / "shared.txt").read_text(encoding="utf8").splitlines()[::6] == ["left-new", "right-new"]
    events = list(EventLog.iter_existing(directory))
    assert len([e for e in events if e["type"] == "report_rejected" and e["reason"] == "slice_delivery"]) == 3
    assert len([e for e in events if e["type"] == "report" and e["report"].get("source_commit")]) == 2
    for side in ("left", "right"):
        assert (snapshot / f"{side}.txt").read_text(encoding="utf-8") == f"delivered {side}"
        assert (source / f"{side}.txt").read_text(encoding="utf-8") == f"working {side}"
        git(candidate, "merge-base", "--is-ancestor", side, "HEAD")
    assert (snapshot / "original.bin").read_bytes() == original
    for saved in (archive, snapshot):
        assert all(not (saved / name).exists() for name in (".git", ".worktrees", ".env", "host-only.txt"))
    assert {file.name: file.read_bytes() for file in source.iterdir() if file.is_file()} == source_files
    assert git_state(host) == host_state
    assert (host / "host-only.txt").read_text(encoding="utf-8") == "uncommitted host edit"
    if existing_repo:
        assert git_state(source, checkout=candidate) == source_state
    else:
        assert not (source / ".git").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is required for project branches")
@pytest.mark.parametrize("nested", [True, False], ids=["inside-host-repo", "outside-host-repo"])
def test_unseeded_heavy_starts_in_its_own_empty_repository(tmp_path, monkeypatch, nested):
    monkeypatch.setenv("FORCHAT_PREFLIGHT_BALANCE", "0")
    host = tmp_path / "host"
    host.mkdir()
    host_file = host / "host-only.txt"
    host_file.write_text("host baseline", encoding="utf-8")
    init_repo(host, host_file.name)
    host_file.write_text("uncommitted host change", encoding="utf-8")
    with (host / ".git/info/exclude").open("a", encoding="utf-8") as excludes:
        excludes.write("\n/.runs/\n")
    before = git_state(host)
    package = tmp_path / "workflows" / "heavy"
    package.mkdir(parents=True)
    (package / "workflow.json").write_text(json.dumps({
        "name": "heavy", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {"lead": {"role": "Create an isolated branch.", "tools": ["git", "report"]}},
    }), encoding="utf-8")
    rounds = [
        tool_chunks([("git", {"args": ["worktree", "add", "-b", "slice", ".worktrees/slice", "HEAD"]})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Branch created."})]),
    ]
    manager = RunManager((host if nested else tmp_path) / ".runs", package.parent,
                         lambda: FakeProvider(rounds), project_root=host, external_tools_factory=build)
    run = manager.start("heavy", "Create a branch from the empty input.")
    wait_for_run(manager, run["id"])
    workspace = Path(run["run_dir"]) / "workspace"
    checkout = workspace / ".worktrees/slice"
    assert Path(git(workspace, "rev-parse", "--show-toplevel")).resolve() == workspace.resolve()
    assert git(workspace, "branch", "--show-current") == "integration"
    assert git(workspace, "ls-tree", "--name-only", "-r", "HEAD") == ""
    assert checkout.is_dir() and git(checkout, "branch", "--show-current") == "slice"
    assert git(checkout, "rev-parse", "HEAD") == git(workspace, "rev-parse", "HEAD")
    assert git_state(host) == before
    assert host_file.read_text(encoding="utf-8") == "uncommitted host change"


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is required for project branches")
def test_restarted_private_workflow_inherits_prepared_seed_and_mode(tmp_path):
    package = tmp_path / "private.json"
    package.write_text(json.dumps({
        "name": "private", "entry": "lead",
        "workers": {
            "lead": {"role": "Dispatch.", "tools": ["report", "spawn"], "can_spawn": ["leaf"]},
            "leaf": {"role": "Inspect.", "tools": ["report"]},
        },
    }), encoding="utf-8")
    seed = tmp_path / "input"
    seed.mkdir()
    (seed / ".gitattributes").write_text("*.txt text eol=lf\n", encoding="utf-8")
    (seed / "input.txt").write_bytes(b"first\r\nsecond\r\n")
    (seed / ".gitignore").write_text("input.txt\n", encoding="utf-8")
    done = tool_chunks([("report", {"verdict": "PASS", "summary": "Done."})])
    runs = tmp_path / "runs"

    def manager_for(stage):
        spawn = tool_chunks([("spawn", {"template": "leaf", "task": stage, "wait": True})])
        responder = TemplateResponder({"lead": [spawn, done], "leaf": [done]})
        return RunManager(runs, tmp_path, lambda: FakeProvider(responder), project_root=tmp_path)

    manager = manager_for("First inspection")
    run_id = "two-stages"
    manager.start_prepared(package, seed, "Read the first copy", run_id, worktrees=True)
    wait_for_run(manager, run_id)
    (seed / "input.txt").write_bytes(b"changed source")
    restarted = manager_for("Second inspection")
    assert restarted.resume(run_id, text="Check again") is True
    wait_for_run(restarted, run_id)
    checkouts = [Path(e["path"]) for e in EventLog.iter_existing(runs / run_id) if e["type"] == "worker_worktree"]
    assert len(checkouts) == len(set(checkouts)) == 3
    for checkout in checkouts:
        assert (checkout / "input.txt").read_bytes() == b"first\r\nsecond\r\n"
        assert checkout.parent == runs / run_id / "workspace" / ".worktrees"


def test_invalid_prepared_git_seed_is_never_published(tmp_path):
    from forchat.run_snapshot import snapshot_workflow

    package = tmp_path / "wf.json"
    package.write_text("{}", encoding="utf-8")
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / ".git").write_text("gitdir: nowhere", encoding="utf-8")
    run = tmp_path / "runs" / "invalid"
    with pytest.raises(ValueError, match="Git"):
        snapshot_workflow(package, run, seed=seed, git_workspace=True)
    assert list(run.parent.iterdir()) == []
