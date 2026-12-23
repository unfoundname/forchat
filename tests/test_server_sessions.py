"""Session / steering / streaming HTTP self-checks."""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir
from test_server import ROOT, _manager, _wait_done

from forchat.event_schema import EventValidationError, normalize_ingest, schema
from forchat.plugin_registry import PluginRegistry
from forchat.plugin_sdk import PluginClient
from forchat.primitives import EventLog, Mailbox
from forchat.providers import FakeProvider, tool_chunks
from forchat.server import RunManager, _make_handler
from forchat.trigger_service import TriggerBackpressure, TriggerService
from forchat.trigger_store import TriggerStore
from forchat.workflow_registry import WorkflowRegistry
from forchat.workflows.runtime_specs import TOOL_SPECS


def test_session_api_and_worker_history() -> None:
    base = tmpdir()
    manager = _manager(base)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        def post(path: str, payload: dict | None = None):
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload or {}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/projects", timeout=5) as response:
            assert "projects" in json.loads(response.read())

        _, session = post("/sessions", {"title": "API 自检", "project_id": "p-test", "project_name": "测试项目"})
        session_id = session["id"]
        status, _ = post(f"/sessions/{session_id}/messages", {"text": "先讨论范围"})
        assert status == 201
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/sessions/{session_id}/messages", timeout=5) as response:
            messages = json.loads(response.read())["messages"]
        assert messages[0]["text"] == "先讨论范围"

        status, started = post(f"/sessions/{session_id}/start", {"workflow": "minimal", "brief_title": "自检", "brief_body": "只跑最小闭环"})
        assert status == 202
        run_id = started["id"]
        _wait_done(manager, run_id)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/runs?session_id={session_id}", timeout=5) as response:
            assert json.loads(response.read())["runs"][0]["id"] == run_id
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/sessions", timeout=5) as response:
            sessions = json.loads(response.read())["sessions"]
        assert next(item for item in sessions if item["id"] == session_id)["status"] == "done"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/runs/{run_id}/workers/n001-root/history", timeout=5) as response:
            assert "events" in json.loads(response.read())
    finally:
        server.shutdown()
        server.server_close()


def test_root_steering_roundtrip() -> None:
    base = tmpdir()
    gate = threading.Event()

    def responder(messages: list[dict]) -> list[dict]:
        gate.wait(5)
        return tool_chunks([("report", {"verdict": "PASS", "summary": "steered root done"})])

    manager = RunManager(
        runs_root=base / ".runs",
        workflows_root=ROOT / "examples" / "workflows",
        provider_factory=lambda: FakeProvider(responder),
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/runs",
            data=json.dumps({"workflow": "minimal", "goal": "steering 自检"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            run_id = json.loads(response.read())["id"]

        deadline = time.time() + 3
        while time.time() < deadline and not manager.live(run_id):
            time.sleep(0.02)

        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/runs/{run_id}/message",
            data=json.dumps({"text": "先收口"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            assert json.loads(response.read())["queued"] is True
        gate.set()
        _wait_done(manager, run_id)
        events = [json.loads(line) for line in (manager.runs_root / run_id / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        assert any(event.get("type") in ("user_steering", "user_steering_queued") for event in events)
    finally:
        server.shutdown()
        server.server_close()


def test_session_reply_stream() -> None:
    base = tmpdir()
    first, second = "技术栈怎么选", "还要支持离线使用。"
    observed = {}

    def responder(messages: list[dict]) -> list[dict]:
        latest = messages[-1].get("content")
        if messages[-1]["role"] == "user" and latest in (first, second):
            observed[latest] = [dict(message) for message in messages]
        return [
            {"choices": [{"delta": {"content": "先定 "}}]},
            {"choices": [{"delta": {"content": "React + Electron"}}]},
            {"choices": [], "usage": {"completion_tokens": 4}},
        ]

    manager = RunManager(
        runs_root=base / ".runs",
        workflows_root=ROOT / "examples" / "workflows",
        provider_factory=lambda: FakeProvider(responder),
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/sessions",
            data=json.dumps({"title": "流式自检", "project_id": "p-test", "project_name": "测试项目"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            session_id = json.loads(response.read())["id"]
        for prompt in (first, second):
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/sessions/{session_id}/messages",
                data=json.dumps({"text": prompt}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=5):
                pass
            request = urllib.request.Request(f"http://127.0.0.1:{port}/sessions/{session_id}/reply-stream", method="POST")
            with urllib.request.urlopen(request, timeout=10) as response:
                stream = response.read().decode("utf-8")
            assert '"delta": "React + Electron"' in stream
            assert '"done": true' in stream
        assert observed[second] == [
            *observed[first],
            {"role": "assistant", "content": "先定 React + Electron"},
            {"role": "user", "content": second},
        ]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/sessions/{session_id}/messages", timeout=5) as response:
            messages = json.loads(response.read())["messages"]
        assert messages[-1]["role"] == "assistant"
        assert messages[-1]["text"] == "先定 React + Electron"
    finally:
        server.shutdown()
        server.server_close()


def test_trigger_event_schema() -> None:
    assert schema()["$id"] == "forchat.trigger_event.v1"
    assert normalize_ingest({"type": "selection", "selection": "hello"})["type"] == "selection"
    try:
        normalize_ingest({"selection": "missing type"})
    except EventValidationError:
        pass
    else:
        raise AssertionError("missing type should fail")


def test_worker_mailbox() -> None:
    mailbox = Mailbox()
    mailbox.put({"kind": "message", "sender": "n002", "text": "hello"})
    mailbox.put({"kind": "steering", "sender": "host", "text": "focus"})
    items = mailbox.drain()
    assert [item["kind"] for item in items] == ["message", "steering"]
    assert mailbox.drain() == []
    assert TOOL_SPECS["send_worker"]["function"]["name"] == "send_worker"


def test_async_event_log() -> None:
    base = tmpdir()
    with patch.dict(os.environ, {"FORCHAT_EVENT_ASYNC": "1"}):
        log = EventLog(base / "run")
        log.append("worker_context", worker_id="n001-root", chars=10)
        assert log.query(type="worker_context")[0]["worker_id"] == "n001-root"
        log.append("worker_error", worker_id="n001-root", error="boom")
        raw = (base / "run" / "events.jsonl").read_text(encoding="utf-8")
        assert "boom" in raw
        log.close()


def test_trigger_fair_claim() -> None:
    base = tmpdir()
    store = TriggerStore(base / "triggers.db")
    try:
        store.set_plugin("alpha", True, True)
        store.set_plugin("beta", True, True)
        store.ingest("alpha", {"type": "text", "text": "a"})
        store.ingest("beta", {"type": "text", "text": "b"})
        assert store.queued_plugins() == ["alpha", "beta"]
        assert store.claim_next("alpha")["plugin_id"] == "alpha"
        assert store.claim_next("beta")["plugin_id"] == "beta"
    finally:
        store.close()


def test_trigger_same_plugin_serial() -> None:
    base = tmpdir()
    store = TriggerStore(base / "triggers.db")
    calls = []

    def slow_start(workflow: str, goal: str) -> dict:
        calls.append(goal)
        time.sleep(0.15)
        return {"id": f"run-{len(calls)}"}

    service = TriggerService(store, slow_start, max_concurrency=4, max_pending_per_plugin=10)
    try:
        service.ingest("browser", {"type": "text", "text": "first", "workflow": "minimal"})
        service.ingest("browser", {"type": "text", "text": "second", "workflow": "minimal"})
        time.sleep(0.05)
        statuses = {event["payload"].get("text"): event["status"] for event in store.events(10)}
        assert statuses["first"] == "processing"
        assert statuses["second"] == "queued"
        deadline = time.time() + 2
        while time.time() < deadline and len(calls) < 2:
            time.sleep(0.01)
        assert len(calls) == 2
    finally:
        service.shutdown(wait=True)
        store.close()


def test_trigger_backpressure() -> None:
    base = tmpdir()
    store = TriggerStore(base / "triggers.db")

    def slow_start(workflow: str, goal: str) -> dict:
        time.sleep(0.2)
        return {"id": "run-bp"}

    service = TriggerService(store, slow_start, max_concurrency=1, max_pending_per_plugin=1)
    try:
        service.ingest("browser", {"type": "text", "text": "first", "workflow": "minimal"})
        try:
            service.ingest("browser", {"type": "text", "text": "second"})
        except TriggerBackpressure:
            pass
        else:
            raise AssertionError("second ingest should be backpressured")
    finally:
        service.shutdown(wait=True)
        store.close()


def test_workflow_catalog_api() -> None:
    base = tmpdir()
    manager = _manager(base)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/workflows", timeout=5) as response:
            data = json.loads(response.read())
        assert any(item["id"] == "minimal" for item in data["workflows"])
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/workflows/minimal", timeout=5) as response:
            item = json.loads(response.read())
        assert item["name"] and item["enabled"] is True
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/workflows/minimal/runs", timeout=5) as response:
            assert json.loads(response.read())["runs"] == []
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/workflows/minimal/run",
            data=json.dumps({"goal": "目录 API 自检"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            started = json.loads(response.read())
        _wait_done(manager, started["id"])
    finally:
        server.shutdown()
        server.server_close()


def test_plugin_manifest_registry() -> None:
    base = tmpdir()
    registry = PluginRegistry(base / "plugins")
    manifest = json.loads((ROOT / "plugins" / "browser" / "plugin.json").read_text(encoding="utf-8"))
    registered = registry.register(manifest)
    assert registered["id"] == "browser"
    assert registry.get("browser")["triggers"]
    assert (base / "plugins" / "browser" / "plugin.json").is_file()


def test_trigger_inbox_and_trust() -> None:
    base = tmpdir()
    old_path = os.environ.get("FORCHAT_TRIGGERS_PATH")
    os.environ["FORCHAT_TRIGGERS_PATH"] = str(base / "triggers.db")
    manager = _manager(base)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        def post(path: str, payload: dict) -> tuple[int, dict]:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())

        status, created = post("/plugins/browser/ingest", {"type": "image", "url": "https://example.test/a.png"})
        assert status == 201
        assert created["event"]["status"] == "queued"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/plugins", timeout=5) as response:
            registry = json.loads(response.read())
        assert registry["manifests"]["browser"]["capabilities"] == ["ingest"]
        sdk = PluginClient(f"http://127.0.0.1:{port}", "browser")
        sdk_event = sdk.emit("selection", {"selection": "from sdk"})
        assert sdk_event["event"]["type"] == "selection"
        deadline = time.time() + 3
        while time.time() < deadline:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/agent", timeout=5) as response:
                agent = json.loads(response.read())["agent"]
            if agent["processed"] >= 1:
                break
            time.sleep(0.02)
        assert agent["name"] and agent["processed"] >= 1

        status, duplicate = post("/plugins/browser/ingest", {"type": "image", "url": "https://example.test/a.png"})
        assert status == 200 and duplicate["duplicate"] is True

        status, direct = post("/plugins/browser/ingest", {
            "type": "text", "text": "直接跑", "workflow": "minimal", "mode": "direct",
        })
        assert status == 201
        direct_id = direct["event"]["id"]
        deadline = time.time() + 3
        run_id = None
        while time.time() < deadline:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/triggers/events", timeout=5) as response:
                events = json.loads(response.read())["events"]
            event = next(item for item in events if item["id"] == direct_id)
            if event["run_id"]:
                run_id = event["run_id"]
                break
            time.sleep(0.02)
        assert run_id
        _wait_done(manager, run_id)

        _, settings = post("/plugins/browser/settings", {"trusted": False, "auto_execute": False})
        assert settings["settings"]["trusted"] is False
        status, waiting = post("/plugins/browser/ingest", {"type": "text", "text": "wait for approval"})
        assert status == 201 and waiting["event"]["status"] == "waiting"
        approve_path = f"/triggers/events/{waiting['event']['id']}/approve"
        malformed = urllib.request.Request(f"http://127.0.0.1:{port}{approve_path}", data=b"{",
                                           headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(malformed, timeout=5):
                raise AssertionError("approval accepted a malformed request body")
        except urllib.error.HTTPError as exc:
            with exc:
                assert exc.code == 400 and json.load(exc) == {"error": "invalid json"}
        status, approved = post(approve_path, {})
        assert status == 200 and approved["event"]["status"] == "queued"
    finally:
        server.shutdown()
        server.server_close()
        if old_path is None:
            os.environ.pop("FORCHAT_TRIGGERS_PATH", None)
        else:
            os.environ["FORCHAT_TRIGGERS_PATH"] = old_path
        shutil.rmtree(base, ignore_errors=True)


def test_template_write() -> None:
    base = tmpdir()
    manager = _manager(base)
    builtin = base / "examples" / "workflows"
    manager.workflow_registry = WorkflowRegistry(builtin, base / ".forchat" / "workflows")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    template_id = f"selfcheck-{int(time.time() * 1000)}"
    target = builtin / template_id
    try:
        payload = {"workflow": {"name": template_id, "version": 1, "entry": "root", "workers": {"root": {"can_spawn": []}}}}
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/workflow-templates/{template_id}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert json.loads(response.read())["saved"] is True
        assert (target / "workflow.json").is_file()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/workflow-templates", timeout=5) as response:
            ids = {item["id"] for item in json.loads(response.read())["templates"]}
        assert template_id in ids
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(target, ignore_errors=True)


def main() -> int:
    checks = [
        ("session API / worker history", test_session_api_and_worker_history),
        ("session reply stream", test_session_reply_stream),
        ("trigger event schema", test_trigger_event_schema),
        ("trigger fair claim", test_trigger_fair_claim),
        ("trigger same-plugin serial", test_trigger_same_plugin_serial),
        ("trigger backpressure", test_trigger_backpressure),
        ("worker mailbox", test_worker_mailbox),
        ("async event log", test_async_event_log),
        ("plugin manifest registry", test_plugin_manifest_registry),
        ("workflow catalog API", test_workflow_catalog_api),
        ("root steering roundtrip", test_root_steering_roundtrip),
        ("trigger inbox / trust", test_trigger_inbox_and_trust),
        ("template write", test_template_write),
    ]
    return run("Session HTTP 自检", checks)


if __name__ == "__main__":
    raise SystemExit(main())
