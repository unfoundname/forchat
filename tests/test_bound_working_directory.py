"""The project folder is the live checkout; run/workspace is terminal evidence."""
import json
from pathlib import Path
from threading import Event

import pytest
from test_project_tasks import _wait

from forchat.project_task_http import _start
from forchat.project_tasks import ProjectTasks
from forchat.project_working_directory import resolve_snapshot_workspace, resolve_working_directory
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build
from forchat.worktree import git_at, initialize_snapshot_repository


@pytest.mark.parametrize("shared", [None, True, False])
def test_live_project_writes_visible_before_delivery_and_preserves_user_git(tmp_path, shared):
    source = tmp_path / "my project"
    source.mkdir()
    note = source / "note.txt"
    note.write_text("committed", encoding="utf-8")
    initialize_snapshot_repository(source)
    head = git_at(source, "rev-parse", "HEAD", timeout=5).stdout
    note.write_text("staged", encoding="utf-8")
    assert git_at(source, "add", "--", "note.txt", timeout=5).returncode == 0
    note.write_text("local edits", encoding="utf-8")
    package = tmp_path / "custom-flow"
    package.mkdir()
    definition = {"name": "custom-flow", "entry": "author", "workers": {
        "author": {"role": "Develop the application", "tools": ["write_file", "report"]}}}
    if shared is not None:
        definition["limits"] = {"shared_workspace": shared}
    (package / "workflow.json").write_text(json.dumps(definition), encoding="utf-8")
    wrote, finish = Event(), Event()

    def respond(messages):
        if messages[-1].get("role") != "tool":
            return tool_chunks([("write_file", {"path": "first.py", "content": "print(1)"})])
        wrote.set()
        if not finish.wait(10):
            raise RuntimeError("test did not release the first write")
        return tool_chunks([("report", {"verdict": "FAIL", "summary": "Unverified installation."})])

    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(respond),
                         external_tools_factory=build, use_worktrees=True)
    store = SessionStore(tmp_path / ".sessions")
    tasks = ProjectTasks(manager, store)
    first = store.create_project("app")["id"]
    second = store.create_project("also bound")["id"]
    for project in (first, second):
        tasks.bind(project, str(source))
    session = store.create("Plan", first, "app", workflow_id="custom-flow")
    turn = store.add_message(session["id"], "user", "Create the feature")
    task = _start(tasks, first, {
        "title": "First change", "requirements": "Create the feature", "acceptance": "Verify first.py",
        "requestId": "first-change", "baseMode": "working-directory", "baseRunId": None, "workflowId": "custom-flow",
        "source": {"sessionId": session["id"], "messageId": turn["id"], "attachmentIds": []},
    })
    run = Path(task["run_dir"])
    try:
        assert wrote.wait(5)
        assert (source / "first.py").read_text() == "print(1)"
        brief = json.loads((source / "forchat-input/task-first-change/brief.json").read_text(encoding="utf-8"))
        assert brief["message_id"] == turn["id"]
        assert not (run / "workspace").exists()
        assert resolve_working_directory(run) == source
        with pytest.raises(ValueError, match="已.*使用这个工作目录"):
            tasks.submit(second, "Concurrent writer", workflow_id="custom-flow")
        assert (source / "note.txt").read_text() == "local edits"
        assert git_at(source, "show", ":note.txt", timeout=5).stdout.strip() == "staged"
        assert git_at(source, "rev-parse", "HEAD", timeout=5).stdout == head
    finally:
        finish.set()
    assert _wait(manager, task)["status"] == "failed"
    assert (source / "first.py").is_file()
    (source / "first.py").write_text("user continued", encoding="utf-8")
    assert (run / "workspace" / "first.py").read_text() == "print(1)"
    assert tasks.binding(first)["accepted_run_id"] is None
    with pytest.raises(ValueError, match="已结束"):
        manager.resume(task["id"])


def test_conflicting_handoff_leaves_existing_files_and_no_orphan_run(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    original = source / "original.txt"
    original.write_text("user data", encoding="utf-8")
    package = tmp_path / "flow"
    package.mkdir()
    (package / "workflow.json").write_text(json.dumps({
        "name": "flow", "entry": "root", "workers": {"root": {"role": "Build", "tools": ["report"]}},
    }), encoding="utf-8")
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider([]))
    sessions = SessionStore(tmp_path / ".sessions")
    project = sessions.create_project("project")["id"]
    tasks = ProjectTasks(manager, sessions)
    tasks.bind(project, str(source))

    def prepare(handoff):
        (handoff / "original.txt").write_text("conflicting input", encoding="utf-8")
        return "Build"

    with pytest.raises(ValueError):
        tasks.submit(project, "Build", workflow_id="flow", prepare=prepare)
    assert original.read_text(encoding="utf-8") == "user data"
    assert not list(manager.runs_root.glob("project-maintenance-*"))
    assert tasks.binding(project)["active_run_id"] is None


def test_prepared_project_snapshot_runs_beneath_the_selected_project(tmp_path):
    project = tmp_path / "selected project"
    project.mkdir()
    seed = tmp_path / "confirmed input"
    seed.mkdir()
    (seed / "note.txt").write_text("baseline", encoding="utf-8")
    package = tmp_path / "snapshot-flow"
    package.mkdir()
    definition = package / "workflow.json"
    definition.write_text(json.dumps({
        "name": "snapshot-flow", "entry": "root", "limits": {"shared_workspace": False},
        "workers": {"root": {"role": "Update the candidate", "tools": ["write_file", "report"]}},
    }), encoding="utf-8")
    provider = FakeProvider([
        tool_chunks([("write_file", {"path": "note.txt", "content": "candidate"})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Updated the candidate"})]),
    ])
    manager = RunManager(tmp_path / "profile" / ".runs", tmp_path, lambda: provider, external_tools_factory=build)

    result = manager.start_prepared(definition, seed, "Build", "project-maintenance-snapshot", project_dir=project)

    run = Path(result["run_dir"])
    assert _wait(manager, result)["status"] == "done"
    workspace = resolve_snapshot_workspace(run)
    assert workspace == project / ".worktrees" / run.name / "workspace"
    assert (workspace / "note.txt").read_text(encoding="utf-8") == "candidate"
    assert (run / "workspace" / "note.txt").read_text(encoding="utf-8") == "candidate"
    assert (seed / "note.txt").read_text(encoding="utf-8") == "baseline"
    assert not (project / "note.txt").exists()
