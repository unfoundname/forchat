"""Single-project CLI snapshots and continuations use one isolated workspace."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat import __main__ as cli
from forchat import atomic_file, subproc
from forchat.input_snapshot import freeze_input_tree, tree_sha256
from forchat.project_input import freeze_project, input_filter
from forchat.providers import FakeProvider, tool_chunks


def test_native_path_keeps_file_identity_and_normalizes_unc(tmp_path, monkeypatch):
    original = tmp_path / "short.txt"
    original.write_text("content", encoding="utf-8")
    actual = Path(atomic_file.native_path(original))
    assert actual.samefile(original)
    assert atomic_file.native_path(actual) == str(actual)
    if sys.platform == "win32":
        assert atomic_file.native_path(Path(r"\\server\share\file")) == r"\\?\UNC\server\share\file"
    monkeypatch.setattr(atomic_file, "os", SimpleNamespace(name="posix"))
    assert atomic_file.native_path(original) == str(original)


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows extended paths")
def test_nested_worker_can_publish_when_only_the_temporary_name_reaches_260(tmp_path):
    parent = tmp_path / ".worktrees" / ("w" * (243 - len(str(tmp_path / ".worktrees"))))
    parent.mkdir(parents=True)
    target = parent / "count.txt"
    assert len(str(parent / "tmpabcdefgh.tmp")) == 260
    assert len(str(target)) < 260
    atomic_file.write_atomic_text(target, "初始值")
    assert target.read_text(encoding="utf-8") == "初始值"
    atomic_file.write_atomic_bytes(target, b"seven")
    assert target.read_bytes() == b"seven"
    assert list(parent.iterdir()) == [target]


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows extended paths")
def test_input_snapshot_freezes_payload_with_long_temporary_filename(tmp_path):
    payload = Path("resources/app/node_modules/use-sync-external-store/cjs/use-sync-external-store-shim/with-selector.development.js")
    source = tmp_path / "s"
    file = source / payload
    file.parent.mkdir(parents=True)
    file.write_bytes(b"same payload bytes")
    extra = 250 - len(str(tmp_path / "d" / "x" / "p" / payload)) + 1
    destination = tmp_path / "d" / ("x" * extra) / "p"
    assert len(str(destination / payload)) == 250
    expected = tree_sha256(source)
    assert freeze_input_tree(source, destination, expected=expected) == expected
    assert freeze_input_tree(source, destination, expected=expected) == tree_sha256(destination) == expected
    assert (destination / payload).read_bytes() == file.read_bytes()
    assert not list(destination.parent.glob(".freeze-*"))


@pytest.mark.parametrize("verdict", ["PASS", "FAIL"])
def test_project_candidate_archives_outputs_before_publishing_terminal_event(tmp_path, verdict):
    from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
    from forchat.project_candidate import freeze_project_candidate

    live = RunWorkspace.at(tmp_path / "project")
    (live.root / "release").mkdir()
    binary = live.root / "release" / "app.bin"
    binary.write_bytes(b"generated output")
    (live.root / "dist").mkdir()
    (live.root / "dist" / "final.js").write_text("frozen", encoding="utf-8")
    (live.root / "dist" / "unrelated.js").touch()
    (live.root / ".env").write_text("private", encoding="utf-8")
    run = live.root / ".runs" / "this-run"
    wf = WorkflowDef.from_dict({"name": "delivery", "entry": "root", "limits": {"shared_workspace": True}, "workers": {
        "root": {"role": "collect the candidate", "tools": ["report"]},
    }}, tmp_path)
    report = {"verdict": verdict, "summary": "result",
              "artifacts": ["release/app.bin", "dist/final.js", ".env"]}
    provider = FakeProvider([tool_chunks([("report", report)])])
    runtime = Runtime(wf, provider, run, workspace=live, before_finish=freeze_project_candidate)
    runtime.start("collect")
    event, = runtime.log.query(type="run_finished")
    archived = run / "workspace"
    binary.write_bytes(b"new project state")
    assert (archived / "release/app.bin").read_bytes() == b"generated output"
    assert (archived / "dist/final.js").read_text() == "frozen"
    assert not any((archived / excluded).exists() for excluded in [".env", ".runs", "dist/unrelated.js"])
    assert tree_sha256(archived) == event["candidate_sha256"]


def test_failed_snapshot_cannot_accept_a_later_copy_of_the_live_project(tmp_path):
    from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
    from forchat.project_candidate import freeze_project_candidate
    from forchat.project_task_review import reviewed_candidate

    run = tmp_path / "run"
    live = RunWorkspace.at(tmp_path / "project")
    (live.root / "main.py").write_text("current", encoding="utf-8")
    # A mismatched pre-existing tree cannot be substituted for this completion.
    (run / "workspace").mkdir(parents=True)
    (run / "workspace" / "main.py").write_text("older", encoding="utf-8")
    wf = WorkflowDef.from_dict({"name": "delivery", "entry": "root", "workers": {
        "root": {"role": "deliver", "tools": ["report"]},
    }}, tmp_path)
    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "done"})])])
    runtime = Runtime(wf, provider, run, workspace=live, before_finish=freeze_project_candidate)
    runtime.start("collect")
    event, = runtime.log.query(type="run_finished")
    assert event["status"] == "failed" and event["candidate_error"]
    assert "candidate_sha256" not in event
    with pytest.raises(ValueError, match="归档"):
        reviewed_candidate(run)


def test_project_cli_edits_snapshot_then_continues_same_run(tmp_path, monkeypatch):
    package = tmp_path / "workflow"
    package.mkdir()
    definition = package / "workflow.json"
    definition.write_text(json.dumps({
        "name": "single", "version": 1, "entry": "worker",
        "limits": {"shared_workspace": True},
        "workers": {"worker": {"role": "Edit the file and report.", "tools": ["read", "edit_file", "report"]}},
    }), encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / "notes.txt").write_text("before", encoding="utf-8")
    (project / ".env.local").write_text("private", encoding="utf-8")
    (project / "node_modules").mkdir()
    (project / "node_modules" / "package.js").write_text("dependency", encoding="utf-8")
    (project / ".screenshots").mkdir()
    (project / ".screenshots" / "other-run.png").write_bytes(b"old screenshot")
    (project / ".gitignore").write_text("personal.preview\n", encoding="utf-8")
    (project / "personal.preview").write_text("private", encoding="utf-8")
    assert subproc.run(["git", "init", "-q"], cwd=project, timeout=10).returncode == 0
    assert subproc.run(["git", "add", "notes.txt"], cwd=project, timeout=10).returncode == 0
    git_index = (project / ".git" / "index").read_bytes()
    local_data = tmp_path / "local"
    monkeypatch.chdir(project)
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(local_data))
    monkeypatch.setenv("FORCHAT_RETRIES", "1")
    monkeypatch.setattr(cli, "connect_from_config", lambda: None)
    monkeypatch.setattr("forchat.settings_store.SettingsStore", lambda: None)
    for key in ("FORCHAT_PROCESS_WORKERS", "FORCHAT_REMOTE_DIR", "FORCHAT_HARD_KILL"):
        monkeypatch.delenv(key, raising=False)

    def run(arguments, old, new):
        provider = FakeProvider([
            tool_chunks([("read", {"path": "notes.txt"})]),
            tool_chunks([("edit_file", {"path": "notes.txt", "old_string": old, "new_string": new})]),
            tool_chunks([("report", {"verdict": "PASS", "summary": "Edited notes.txt"})]),
        ])
        monkeypatch.setattr("forchat.providers.deepseek.DeepSeekProvider", lambda: provider)
        monkeypatch.setattr(sys, "argv", ["forchat", *map(str, arguments)])
        with pytest.raises(SystemExit) as done:
            cli.main()
        assert done.value.code == 0

    run(["--project-dir", ".", "--workflow", definition, "Edit the note"], "before", "first")
    from forchat.project_working_directory import resolve_snapshot_workspace

    directory, = (local_data / ".runs").iterdir()
    workspace = resolve_snapshot_workspace(directory)
    assert workspace == project / ".worktrees" / directory.name / "workspace"
    assert not (directory / "workspace").exists()
    assert (workspace / "notes.txt").read_text() == "first"
    assert (workspace / ".gitignore").is_file()
    assert not any((workspace / name).exists() for name in (
        ".env.local", "node_modules", ".git", ".screenshots", "personal.preview",
    ))
    assert not (project / ".runs").exists()
    run(["--resume", directory, "Update it again."], "first", "continued")
    assert (workspace / "notes.txt").read_text() == "continued"
    assert (project / "notes.txt").read_text() == "before"
    assert (project / ".git" / "index").read_bytes() == git_index


def test_reply_attachment_survives_the_additional_staging_path(tmp_path):
    from forchat.run_snapshot import snapshot_workflow

    seed = tmp_path / "seed"
    payload = Path("attachments", "a-" + "a" * 32 + ".webm")
    (seed / payload).parent.mkdir(parents=True)
    (seed / payload).write_bytes(b"original recording")
    package = tmp_path / "workflow.json"
    package.write_text("{}", encoding="utf8")
    run = "interaction-" + "b" * 32
    padding = 247 - len(str(tmp_path / run / "workspace" / payload))
    destination = tmp_path / ("x" * max(1, padding)) / run
    snapshot_workflow(package, destination, seed=seed)
    assert (destination / "workspace" / payload).read_bytes() == b"original recording"


def test_bad_project_input_leaves_no_published_run(tmp_path):
    from forchat.run_snapshot import snapshot_workflow

    package = tmp_path / "definition"
    package.mkdir()
    (package / "workflow.json").write_text("{}", encoding="utf-8")
    target = tmp_path / "runs" / "only"
    with pytest.raises(ValueError):
        snapshot_workflow(package / "workflow.json", target, seed=tmp_path / "missing", full_package=True)
    assert not list(target.parent.iterdir())
    with pytest.raises(ValueError):
        freeze_project(package, package / "recursive")


def test_accepted_snapshot_keeps_only_verified_build_outputs(tmp_path):
    workspace = (tmp_path / "input").resolve()
    (workspace / "dist" / "assets").mkdir(parents=True)
    (workspace / "dist" / "assets" / "index.js").write_text("verified", encoding="utf-8")
    (workspace / "dist" / "assets" / "unchecked.js").write_text("skipped", encoding="utf-8")
    (workspace / "dist" / ".env").write_text("private", encoding="utf-8")
    (workspace / "source.js").write_text("source", encoding="utf-8")
    output = (tmp_path / "accepted").resolve()
    freeze_input_tree(workspace, output, ignore=input_filter(
        workspace, use_git=False, verified_outputs=["dist/assets/index.js", "dist/.env"],
    ))
    assert sorted(path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()) == [
        "dist/assets/index.js", "source.js",
    ]
