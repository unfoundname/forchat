"""Registered implementation trees follow the frozen template across entry points."""
import json
import shutil
from pathlib import Path

import pytest

from forchat import __main__ as cli
from forchat.cli_resume import execution_paths
from forchat.primitives import EventLog, Runtime
from forchat.project_task_http import _start
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_definition import load_definition
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build
from forchat.tools._files import backup_existing
from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository
from test_project_task_input import _image
from test_project_tasks import _wait
from _support import git
from test_slice_merge import child_of, deliver, wait


pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="Worktrees need Git")


@pytest.fixture
def package(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCHAT_WORKTREES", raising=False)
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(tmp_path / "profile"))
    path = tmp_path / "workflows" / "custom" / "workflow.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "name": "custom", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate.", "can_spawn": ["work"],
                     "tools": ["spawn", "wait_workers", "bash", "report"]},
            "work": {"role": "Deliver.", "can_spawn": ["work"], "implementation_worktree": True,
                     "tools": ["spawn", "report"]},
        },
    }), encoding="utf-8")
    return path


def _provider():
    return FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "Ready."})])])


def _manager(tmp_path):
    return RunManager(tmp_path / "profile" / ".runs", tmp_path / "workflows", _provider, project_root=tmp_path)


def _saved_factory(directory):
    events = list(EventLog.iter_existing(directory))
    limits = next(e for e in reversed(events) if e["type"] == "run_resource_limits")
    assert limits["worktrees"] and limits["seeded_worktrees"]
    return execution_paths(load_definition(directory / "workflow.json"), directory)[1]


@pytest.mark.parametrize("seeded", [False, True])
def test_manager_and_cli_reuse_the_private_snapshot(tmp_path, package, seeded):
    manager = _manager(tmp_path)
    if seeded:
        seed = tmp_path / "seed"
        seed.mkdir()
        (seed / "input.txt").write_bytes(b"frozen input")
        run = manager.start_prepared(package, seed, "Check input", "custom-seeded")
    else:
        run = manager.start("custom", "Create from scratch")
    assert _wait(manager, run)["status"] == "done"
    directory = Path(run["run_dir"])
    workspace = directory / "workspace"
    factory = _saved_factory(directory)
    assert factory.repo == workspace and factory.target_root == workspace / ".worktrees"
    checkout = factory.target_root / "leaf"
    factory.ensure_slice(checkout, workspace)
    assert factory.revision(checkout) == factory.revision(workspace)
    if seeded:
        assert (checkout / "input.txt").read_bytes() == b"frozen input"
    assert not (tmp_path / ".git").exists()


@pytest.mark.parametrize("selected", [False, True])
def test_cli_snapshot_can_resume_in_server_without_a_limits_event(tmp_path, package, monkeypatch, selected):
    project = tmp_path / "existing" if selected else None
    if project:
        project.mkdir()
        (project / "note.txt").write_bytes(b"user file")
    monkeypatch.setattr(cli, "connect_from_config", lambda: None)
    started = []

    def execute(workflow, directory, goal):
        workspace, factory, finalize = execution_paths(workflow, directory)
        parent = project / ".worktrees" / directory.name if project else directory
        assert workspace.root == factory.repo == parent / "workspace"
        assert factory.target_root == workspace.root / ".worktrees"
        if project:
            assert (workspace.root / "note.txt").read_bytes() == b"user file"
            assert not (project / ".git").exists()
        runtime = Runtime(workflow, _provider(), directory, workspace=workspace, worktree_factory=factory,
                          before_finish=finalize)
        try:
            assert runtime.start(goal).status == "done"
            started.append((directory.name, factory))
        finally:
            runtime.log.close()
        return 0

    monkeypatch.setattr(cli, "_execute", execute)
    assert cli._run_workflow(package, "Check input", project) == 0
    run, factory = started[0]
    manager = _manager(tmp_path)
    assert manager.resume(run, text="Check again")
    assert _wait(manager, {"id": run})["status"] == "done"
    assert _saved_factory(manager.runs_root / run) == factory


@pytest.mark.parametrize("initial", ["empty", "ordinary", "unborn", "existing"])
def test_bound_project_initializes_only_a_new_empty_directory(tmp_path, package, initial, monkeypatch):
    source = tmp_path / "selected project"
    source.mkdir()
    if initial != "empty":
        (source / "local.txt").write_bytes(b"untouched")
    if initial == "unborn":
        assert git_at(source, "init", "--quiet", timeout=10).returncode == 0
    if initial == "existing":
        initialize_snapshot_repository(source)
        (source / "local.txt").write_bytes(b"pending edit")
    manager = _manager(tmp_path)
    sessions = SessionStore(tmp_path / "profile" / ".sessions")
    project = sessions.create_project("Test")["id"]
    tasks = ProjectTasks(manager, sessions)
    tasks.bind(project, str(source))
    monkeypatch.setattr(manager, "_add_run", lambda _ticket: "queued")

    def prepare(seed):
        (seed / "brief.txt").write_bytes(b"task")
        return "Start"

    if initial in ("ordinary", "unborn"):
        with pytest.raises(ValueError, match="Git 起点"):
            tasks.submit(project, "Start", workflow_id="custom", prepare=prepare)
        assert (source / "local.txt").read_bytes() == b"untouched"
        assert not (source / "brief.txt").exists()
        assert (source / ".git").exists() == (initial == "unborn")
        assert not tasks.binding(project)["active_run_id"]
        return
    started = tasks.submit(project, "Start", workflow_id="custom", prepare=prepare)
    runtime = manager._runtimes[started["id"]]
    try:
        factory = runtime.worktree_factory
        assert factory.repo == source and factory.target_root == source / ".worktrees" / started["id"]
        assert execution_paths(runtime.wf, runtime.dir)[1] == factory
        tree = factory.target_root / "part"
        factory.ensure_slice(tree, source)
        assert factory.revision(source) == factory.revision(tree)
        assert (source / "brief.txt").read_bytes() == b"task" and not (tree / "brief.txt").exists()
        if initial == "existing":
            assert (tree / "local.txt").read_bytes() == b"untouched"
            assert (source / "local.txt").read_bytes() == b"pending edit"
    finally:
        runtime.release_execution_reservation()
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_recursive_workers_never_use_the_host_as_a_missing_seed(tmp_path, package):
    manager = _manager(tmp_path)
    with pytest.raises(ValueError, match="worktrees"):
        manager.start("custom", "Disabled", worktrees=False)
    assert not list(manager.runs_root.glob("custom-*"))

    started = manager.start("custom", "Build")
    assert _wait(manager, started)["status"] == "done"
    directory = Path(started["run_dir"])
    marker = directory / "workspace" / ".git"
    marker.rename(marker.with_name("disconnected-git"))
    with pytest.raises(ValueError, match="Git 起点"):
        execution_paths(load_definition(package), directory)
    with pytest.raises(ValueError, match="Git 起点"):
        _manager(tmp_path).resume(started["id"], text="Continue")


@pytest.mark.parametrize("live", [True, False], ids=["existing-git", "nonempty-snapshot"])
def test_project_page_handoff_and_screenshots_survive_registered_merge(tmp_path, package, monkeypatch, live):
    source = tmp_path / "user project"
    source.mkdir()
    (source / "name.txt").write_bytes(b"initial")
    initialize_snapshot_repository(source)
    excludes = source / ".git/info/exclude"
    excludes.write_bytes(b"# User rules\n")
    config = source / ".git/config"
    original_config = config.read_bytes()
    manager = _manager(tmp_path)
    manager.external_tools_factory = build
    sessions = SessionStore(tmp_path / "profile" / ".sessions")
    project = sessions.create_project("Sample")["id"]
    tasks = ProjectTasks(manager, sessions)
    tasks.bind(project, str(source))
    session = sessions.create("Plan", project, "Sample", workflow_id="custom")
    image = _image()
    turn = sessions.add_message(session["id"], "user", "Update the name.", [image])
    monkeypatch.setattr(manager, "_add_run", lambda _ticket: "queued")
    started = _start(tasks, project, {
        "title": "Rename", "requirements": "Change the name.", "acceptance": "Check name.txt",
        "requestId": "name-task", "baseRunId": None, "workflowId": "custom",
        **({"baseMode": "working-directory"} if live else {}),
        "source": {"sessionId": session["id"], "messageId": turn["id"],
                   "attachmentIds": [turn["attachments"][0]["id"]]},
    })
    runtime = manager._runtimes[started["id"]]
    try:
        root = runtime.workspace.root
        handoff = root / "forchat-input/task-name-task"
        brief = handoff / "brief.json"
        assert (handoff / "conversation.json").is_file()
        assert (root / json.loads(brief.read_bytes())["attachments"][0]["path"]).read_bytes() == image.content
        factory = execution_paths(runtime.wf, runtime.dir)[1]
        assert factory == runtime.worktree_factory
        parent = runtime._create_worker("root", "Integrate.", None, 0)
        runtime._root_id = parent.id
        runtime._bind_worker_workspace(parent)
        parent.status = "running"
        child, tree = child_of(runtime, parent, "updated")
        backup_existing(tree / "name.txt", root)
        for directory in (root, tree):
            (directory / ".screenshots").mkdir()
            (directory / ".screenshots/preview.png").write_bytes(image.content)
        commit = deliver(runtime, child, tree)
        original = brief.read_bytes()
        brief.write_bytes(b"modified")
        with pytest.raises(ValueError, match="未提交"):
            factory.delivery_revision(root, [])
        brief.write_bytes(original)
        assert commit in wait(runtime, parent, merge=True)
        assert factory.revision(root) == commit and (root / "name.txt").read_bytes() == b"updated"
        assert (source / "name.txt").read_bytes() == (b"updated" if live else b"initial")
        assert excludes.read_bytes() == b"# User rules\n" and config.read_bytes() == original_config
        assert not git(root, "ls-files", "--", ".screenshots", ".forchat-backups")
        if live:
            assert not git(root, "ls-files", "--", "forchat-input")
    finally:
        runtime.release_execution_reservation()
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_only_untracked_image_evidence_can_be_left_out_of_a_delivery(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    screenshot = source / ".screenshots/view.png"
    screenshot.parent.mkdir()
    initialize_snapshot_repository(source)
    factory = GitWorktreeFactory(source, source / ".worktrees")
    for name in ("forchat-input/task-name-task/brief.json", ".screenshots/edit.py",
                 ".screenshots/view.png", ".forchat-backups/invented.txt", "pending.txt"):
        path = source / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"pending")
        with pytest.raises(ValueError, match="未提交"):
            factory.delivery_revision(source, [])
        path.unlink()
    screenshot.write_bytes(_image().content)
    base = factory.delivery_revision(source, [])
    tree = factory.target_root / "conflicting"
    factory.ensure_slice(tree, source)
    (tree / ".screenshots").mkdir()
    (tree / ".screenshots/view.png").write_bytes(_image(color=(1, 2, 3)).content)
    git(tree, "add", "--", ".screenshots/view.png")
    git(tree, "commit", "-qm", "Add a conflicting picture")
    with pytest.raises(ValueError, match="覆盖"):
        factory.prepare_merge(source, base, factory.revision(tree), base)
    assert screenshot.read_bytes() == _image().content

    git(source, "add", "--", ".screenshots/view.png")
    with pytest.raises(ValueError, match="未提交"):
        factory.delivery_revision(source, [])
    git(source, "commit", "-qm", "Track the original screenshot")
    screenshot.write_bytes(_image(color=(1, 2, 3)).content)
    with pytest.raises(ValueError, match="未提交"):
        factory.delivery_revision(source, [])
