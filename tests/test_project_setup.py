"""The desktop setup path binds an explicit directory before project registration."""
import json
import threading
import time
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from forchat.project_setup import create_project_with_source
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def test_setup_validates_directory_and_rolls_back_when_registration_fails(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "README.md").write_text("keep this file", encoding="utf-8")
    store = SessionStore(tmp_path / "sessions")
    tasks = ProjectTasks(SimpleNamespace(runs_root=tmp_path / "runs"), store)
    initial = store.list_projects()
    payload = {"name": "聊天项目", "source": str(source), "mode": "empty"}
    with pytest.raises(ValueError, match="请选择空目录"):
        create_project_with_source(tasks, payload)
    assert store.list_projects() == initial
    assert not tasks.root.exists()

    payload["mode"] = "existing"
    with monkeypatch.context() as failed:
        def cannot_save():
            raise OSError("project store failed")

        failed.setattr(store, "_save", cannot_save)
        with pytest.raises(OSError, match="project store failed"):
            create_project_with_source(tasks, payload)
    assert store.list_projects() == initial
    assert list(tasks.root.glob("*/binding.json")) == []

    project = create_project_with_source(tasks, payload)
    assert tasks.binding(project["id"])["source"] == str(source)
    assert (source / "README.md").read_text(encoding="utf-8") == "keep this file"


def test_configured_empty_project_can_publish_a_first_version(tmp_path):
    package = tmp_path / "project-maintenance"
    package.mkdir()
    (package / "workflow.json").write_text(json.dumps({
        "name": package.name, "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Lead", "tools": ["spawn", "report"], "can_spawn": ["create", "review"],
                     "required_review": "review"},
            "create": {"role": "Create a file", "tools": ["write_file", "report"]},
            "review": {"role": "Review independently", "tools": ["report"]},
        },
    }), encoding="utf-8")
    passed = tool_chunks([("report", {"verdict": "PASS", "summary": "Passed"})])
    responder = TemplateResponder({
        "lead": [*[
            tool_chunks([("spawn", {"template": worker, "task": worker, "wait": True})])
            for worker in ("create", "review")
        ], passed],
        "create": [tool_chunks([("write_file", {"path": "README.md", "content": "v1"})]), passed],
        "review": [passed],
    })
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(responder), external_tools_factory=build)
    handler = _make_handler(manager)
    tasks = manager.project_tasks
    source = tmp_path / "blank"
    source.mkdir()
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"

        def post_project(payload, **headers):
            request = Request(origin + "/projects", data=json.dumps(payload).encode("utf-8"),
                              headers={"Content-Type": "application/json", **headers})
            with urlopen(request, timeout=10) as response:
                return json.load(response)

        try:
            payload = {"name": "聊天项目", "source": str(source), "mode": "empty"}
            with pytest.raises(HTTPError) as denied:
                post_project(payload, Origin="https://other.example")
            assert denied.value.code == 403
            assert all(project["name"] != payload["name"] for project in tasks.sessions.list_projects())
            legacy = post_project({"name": "旧接口项目"})
            assert tasks.binding(legacy["id"]) is None
            project = post_project(payload)
            run = tasks.submit(project["id"], "Create a README")
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                status = manager.status(run["id"])
                if status and not status.get("alive"):
                    break
                time.sleep(0.02)
            else:
                pytest.fail("first run did not finish")
            version, = tasks.versions(project["id"])
            snapshot, _ = tasks.accepted_version(project["id"], run["id"])
            assert version["number"] == 1
            assert version["base_run_id"] is None
            assert (snapshot / "README.md").read_text(encoding="utf-8") == "v1"
            assert (source / "README.md").read_text(encoding="utf-8") == "v1"
            (source / "README.md").write_text("working edit", encoding="utf-8")
            assert (snapshot / "README.md").read_text(encoding="utf-8") == "v1"
        finally:
            server.shutdown()
            thread.join(timeout=5)
            handler.stop_triggers()
