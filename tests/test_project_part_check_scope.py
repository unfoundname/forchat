"""The normal project submit path freezes only the selected part's checks."""
import json
from hashlib import sha256
from pathlib import Path

import pytest
from test_project_tasks import _report, _wait

from forchat.primitives import EventLog
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def manifest(part):
    return Path(f"forchat-input/{part}-check-scope.json")


def scope(part):
    return {"checks": [{"script": f"verify_{part}.py", "name": part}], "candidate_files": [f"{part}.txt"]}


def checked(arguments, *, receipt=True):
    return tool_chunks([
        ("run_checks", arguments),
        ("report", {"verdict": "PASS", "summary": "checked", "include_check_receipt": receipt}),
    ])


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_PREFLIGHT_BALANCE", "0")
    package = tmp_path / "heavy"
    package.mkdir()
    parts = ("frontend", "backend")
    (package / "workflow.json").write_text(json.dumps({
        "name": "heavy", "entry": "lead", "limits": {"shared_workspace": True},
        "parts": {part: {"name": part, "entry": part} for part in parts},
        "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "report"],
                     "can_spawn": ["review"], "required_review": "review"},
            "review": {"role": "Review.", "tools": ["run_checks", "report"]},
            **{part: {"role": "Check frozen scope.", "tools": ["run_checks", "report"],
                      "require_checks": True} for part in parts},
        },
    }), encoding="utf-8")
    independent = tool_chunks([("spawn", {"template": "review", "task": "Review", "wait": True,
                                          "check_scope": scope("frontend")})])
    responder = TemplateResponder({
        "lead": [independent, _report("PASS")], "review": [checked({})],
        "frontend": [checked({})], "backend": [checked({})],
    })
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(responder), external_tools_factory=build)
    store = SessionStore(tmp_path / ".sessions")
    tasks = ProjectTasks(manager, store)
    manager.project_tasks = tasks
    project_id = store.create_project("Heavy parts")["id"]
    source = tmp_path.resolve() / "working"
    source.mkdir()
    (source / "forchat-input").mkdir()
    for part in parts:
        (source / f"{part}.txt").write_text(part, encoding="utf-8")
        (source / f"verify_{part}.py").write_text(
            f"from pathlib import Path\nassert Path('{part}.txt').read_text() == '{part}'\n", encoding="utf-8",
        )
        (source / manifest(part)).write_text(json.dumps({part: scope(part)}), encoding="utf-8")
    tasks.bind(project_id, str(source))
    return manager, tasks, project_id, source


@pytest.mark.parametrize("part, archived", [("frontend", False), ("backend", True)])
def test_normal_part_binds_correct_manifest_and_receipt(project, monkeypatch, part, archived):
    manager, tasks, project_id, source = project
    declaration = (source / manifest(part)).read_bytes()
    base = {}
    if archived:
        full = tasks.submit(project_id, "Accepted baseline", workflow_id="heavy", expected_empty_base=True)
        assert _wait(manager, full)["status"] == "done"
        base["base_run_id"] = full["id"]
        # This live manifest would fail validation if submit read the wrong base.
        (source / manifest(part)).write_text("corrupted outside accepted baseline", encoding="utf-8")
    else:
        base["base_mode"] = "working-directory"
        add_run = manager._add_run

        def change_after_freezing(ticket):
            (source / manifest(part)).write_text("changed after freeze", encoding="utf-8")
            return add_run(ticket)

        monkeypatch.setattr(manager, "_add_run", change_after_freezing)

    result = tasks.submit(project_id, "Check only the requested part", workflow_id="heavy", part_id=part, **base)
    assert _wait(manager, result)["status"] == "done"
    run = Path(result["run_dir"])
    definition = json.loads((run / "workflow.json").read_text(encoding="utf-8"))
    assert definition["workers"][part]["check_scope_source"] == {
        "path": manifest(part).as_posix(), "key": part, "sha256": sha256(declaration).hexdigest(),
    }
    frozen = json.loads((run / "check-scopes.json").read_text(encoding="utf-8"))
    assert set(frozen) == {part} and frozen[part]["source_sha256"] == sha256(declaration).hexdigest()
    assert frozen[part]["scope"]["checks"] == scope(part)["checks"]
    events = list(EventLog.iter_existing(run))
    receipt, = [event["report"]["check_receipt"] for event in events if event["type"] == "report"]
    assert set(receipt["candidate_files"]) == {f"{part}.txt"}
    assert receipt["baseline"] == frozen[part]["baseline"]


@pytest.mark.parametrize(("part", "declaration", "problem"), [
    ("frontend", "{", "有效的 UTF-8 JSON"), ("backend", '{"unrelated":{}}', "缺少 backend"),
])
def test_invalid_part_scope_is_rejected_before_any_run(project, part, declaration, problem):
    manager, tasks, project_id, source = project
    (source / manifest(part)).write_text(declaration, encoding="utf-8")
    with pytest.raises(ValueError, match=problem):
        tasks.submit(project_id, "Check requested part", workflow_id="heavy", part_id=part,
                     base_mode="working-directory")
    assert not manager.runs_root.exists() or not list(manager.runs_root.iterdir())


def test_changed_manifest_between_admission_and_runtime_has_no_check_receipt(project, monkeypatch):
    manager, tasks, project_id, source = project
    start = manager.start_prepared

    def change_before_freezing(*args, **kwargs):
        (source / manifest("backend")).write_text(json.dumps({"backend": scope("frontend")}), encoding="utf-8")
        return start(*args, **kwargs)

    monkeypatch.setattr(manager, "start_prepared", change_before_freezing)
    result = tasks.submit(project_id, "Check backend", workflow_id="heavy", part_id="backend",
                          base_mode="working-directory")
    assert _wait(manager, result)["status"] == "failed"
    run = Path(result["run_dir"])
    frozen = json.loads((run / "check-scopes.json").read_text(encoding="utf-8"))
    assert "SHA-256 不匹配" in frozen["backend"]["problem"]
    events = list(EventLog.iter_existing(run))
    assert not any(event["type"] in ("tool_call", "checks_result", "worker_created") for event in events)


def test_absent_scope_leaves_existing_check_definition_unbound(project):
    manager, tasks, project_id, source = project
    (source / manifest("backend")).unlink()
    responder = TemplateResponder({"backend": [checked(scope("backend"), receipt=False)]})
    manager.provider_factory = lambda: FakeProvider(responder)
    result = tasks.submit(project_id, "Check without a prepared scope", workflow_id="heavy", part_id="backend",
                          base_mode="working-directory")
    assert _wait(manager, result)["status"] == "done"
    run = Path(result["run_dir"])
    definition = json.loads((run / "workflow.json").read_text(encoding="utf-8"))
    assert "check_scope_source" not in definition["workers"]["backend"]
    assert not (run / "check-scopes.json").exists()
