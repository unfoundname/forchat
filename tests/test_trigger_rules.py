import datetime as dt
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from forchat.trigger_rule_http import public_event
from forchat.trigger_rules import RuleConflict, scheduled_slot
from forchat.trigger_service import TriggerBackpressure, TriggerService
from forchat.trigger_store import TriggerStore


def test_persisted_browser_action_obeys_trust_and_keeps_input(tmp_path):
    store = TriggerStore(tmp_path / "inbox.db")
    started = []
    finished = threading.Event()

    def start(workflow, goal, payload, event_id):
        started.append((workflow, goal, payload, event_id))
        finished.set()
        return {"id": "run-from-event"}

    service = TriggerService(store, start_rule=start, workflow_exists=lambda name: name == "minimal")
    try:
        store.set_plugin("browser", trusted=False, auto_execute=False)
        rule = service.save_rule({"name": "看这段视频", "source": "browser", "action": "dot", "instruction": "解释构图"})
        request = {"type": "video", "rule_id": rule["id"], "note": "注意背景", "position_seconds": 133,
                   "page_url": "https://example.test/watch", "url": "https://example.test/video.mp4",
                   "workflow": "unbound", "frames": [{"seconds": 133, "data_url": "data:image/jpeg;base64,AAAA"}],
                   "dedupe_key": "browser-click"}
        event, duplicate = service.ingest("browser", request)
        assert event["status"] == "waiting" and not duplicate
        assert service.ingest("browser", request)[1] is True
        # Editing the definition must not silently change the action of an existing event.
        service.save_rule({"action": "workflow", "workflow": "minimal"}, rule["id"])
        service.approve(event["id"])
        assert finished.wait(2)
        workflow, goal, payload, event_id = started[0]
        assert workflow is None and event_id == event["id"]
        assert "解释构图" in goal and "133" in goal and "注意背景" in goal and request["url"] in goal
        assert "data:image" not in goal and "unbound" not in goal
        assert payload["frames"] == request["frames"] and "workflow" not in payload
        service.shutdown(wait=True)
        shown = public_event(store.events(1)[0])
        assert shown["rule_id"] == rule["id"] and shown["run_id"] == "run-from-event"
        assert shown["payload"]["frame_count"] == 1 and "data:image" not in json.dumps(shown)
        assert shown["status"] == "done"
        with pytest.raises(ValueError):
            service.save_rule({"workflow": "missing"}, rule["id"])
    finally:
        service.shutdown(wait=True)
        store.close()


def test_schedule_queues_latest_missed_slot_once_across_stores(tmp_path):
    path = tmp_path / "clock.db"
    first = TriggerStore(path)
    rule = first.save_rule({"name": "工作日巡检", "source": "schedule", "time": "09:00", "weekdays_only": True})
    first.close()
    first, second = TriggerStore(path), TriggerStore(path)
    try:
        # Use a later Sunday and assert that catch-up is Friday, and the next due slot Monday.
        day = dt.datetime.fromtimestamp(rule["next_at"]).date() + dt.timedelta(days=10)
        sunday = day + dt.timedelta(days=(6-day.weekday()) % 7)
        now = dt.datetime.combine(sunday, dt.time(12)).timestamp()
        with ThreadPoolExecutor(2) as pool:
            ticks = list(pool.map(lambda store: store.enqueue_due(now), (first, second)))
        assert sum(map(len, ticks)) == 1
        event, = first.events()
        assert event["status"] == "queued"
        slot = dt.datetime.fromtimestamp(event["payload"]["scheduled_at"])
        assert slot.date() == sunday - dt.timedelta(days=2) and slot.time() == dt.time(9)
        updated = second.rule(rule["id"])
        assert updated["next_at"] == scheduled_slot(updated, now, future=True)
        assert dt.datetime.fromtimestamp(updated["next_at"]).date() == sunday + dt.timedelta(days=1)
        assert second.enqueue_due(now) == []
        first.save_rule({"enabled": False}, rule["id"])
        assert second.rule(rule["id"])["next_at"] is None
        assert second.enqueue_due(now + 86400 * 30) == []
    finally:
        first.close()
        second.close()


def test_webhook_binding_is_secret_scoped_durable_and_deduplicated(tmp_path):
    store = TriggerStore(tmp_path / "webhook.db")
    try:
        rule = store.save_rule({"name": "群想法", "source": "webhook", "action": "inbox"})
        rule_id = rule["id"]
        key = store.hook_key(rule_id)
        assert key and key not in json.dumps(store.rules())
        with pytest.raises(PermissionError):
            store.bind_event(rule_id, "webhook", {"type": "message"}, "invalid")
        with pytest.raises(ValueError):
            store.bind_event(rule_id, "browser", {"type": "page"})
        body = {"type": "message", "text": "来自群聊", "workflow": "unbound", "dedupe_key": "msg1"}
        event, duplicate = store.bind_event(rule_id, "webhook", body, key)
        assert not duplicate and event["binding"]["action"] == "inbox"
        assert "workflow" not in event["payload"] and event["status"] == "queued"
        assert store.bind_event(rule_id, "webhook", body, key)[1]
        store.save_rule({"enabled": False}, rule_id)
        assert key == store.hook_key(rule_id)
        with pytest.raises(RuleConflict):
            store.bind_event(rule_id, "webhook", body, key)
    finally:
        store.close()


def test_automation_http_browser_webhook_preview_and_origin(tmp_path, monkeypatch):
    from test_server import _manager

    from forchat.providers import FakeProvider, tool_chunks
    from forchat.server import _make_handler
    from forchat.tool_bridge import build

    monkeypatch.setenv("FORCHAT_TRIGGERS_PATH", str(tmp_path / "http.db"))
    manager = _manager(tmp_path)
    note = "[新的想法](https://example.test/idea)"
    manager.external_tools_factory = build

    def respond(messages):
        results = [msg["content"] for msg in messages if msg["role"] == "tool"]
        if not results:
            return tool_chunks([("read", {"path": "source/event.json"})])
        if len(results) == 1:
            assert "https://example.test/idea" in results[0]
            return tool_chunks([("write_artifact", {"name": "capture.md", "content": note})])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "已整理",
                                         "artifacts": ["artifacts/n001-dot-capture.md"]})])

    manager.provider_factory = lambda: FakeProvider(respond)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def request(path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(base + path, data, headers={"Content-Type": "application/json", **(headers or {})})
        with urlopen(req, timeout=5) as response:
            return json.load(response)

    try:
        with pytest.raises(HTTPError) as error:
            request("/triggers/rules", {"name": "cross-site"}, {"Origin": "https://unrelated.invalid"})
        assert error.value.code == 403
        hook = request("/triggers/rules", {"source": "webhook", "name": "保存想法"})["rule"]["id"]
        browser = request("/triggers/rules", {"source": "browser", "name": "视频笔记"})["rule"]["id"]
        exposed = request("/triggers/browser-rules")["rules"]
        assert {"id": browser, "name": "视频笔记", "action": "inbox"} in exposed
        assert {"id": "browser-dot", "name": "交给 Dot", "action": "dot"} in exposed
        with pytest.raises(HTTPError) as error:
            request("/plugins/browser/ingest", {"type": "page", "rule_id": browser}, {"Origin": "https://unrelated.invalid"})
        assert error.value.code == 403
        assert "试运行" in request(f"/triggers/rules/{hook}/preview", {})["summary"]
        assert request("/triggers/events") == {"events": []}
        key = request(f"/triggers/rules/{hook}/key", {})["key"]
        with pytest.raises(HTTPError) as error:
            request(f"/triggers/hooks/{hook}", {"text": "注意首次体验"})
        assert error.value.code == 403
        result = request(f"/triggers/hooks/{hook}", {"text": "注意首次体验"}, {"X-ForChat-Hook-Key": key})
        assert result["event"]["rule_id"] == hook
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            latest = request("/triggers/events")["events"][0]
            if latest["status"] == "done":
                break
            time.sleep(.02)
        assert latest["result"]["status"] == "inbox" and latest["run_id"] is None
        result = request("/plugins/browser/ingest", {
            "type": "page", "rule_id": "browser-dot", "page_title": "新的想法",
            "page_url": "https://example.test/idea",
        }, {"Origin": "chrome-extension://test-extension"})
        event_id = result["event"]["id"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            events = request("/triggers/events")["events"]
            dot = next(event for event in events if event["id"] == event_id)
            if dot.get("run_status") == "done":
                break
            time.sleep(.15)
        assert dot.get("run_status") == manager.status(dot["run_id"])["status"] == "done"
        artifact, = (manager.runs_root / dot["run_id"] / "artifacts").glob("*-capture.md")
        assert artifact.read_text(encoding="utf-8") == note
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.RequestHandlerClass.stop_triggers()


def test_seeded_rule_keeps_user_edits_and_recovers_only_dead_owner(tmp_path):
    path = tmp_path / "recovery.db"
    store = TriggerStore(path)
    event, _ = store.bind_event("browser-dot", "browser", {"type": "video"})
    store.claim_next("browser")
    store.save_rule({"enabled": False, "name": "我的收藏"}, "browser-dot")
    store.close()
    reopened = TriggerStore(path)
    try:
        assert not reopened.rule("browser-dot")["enabled"] and reopened.rule("browser-dot")["name"] == "我的收藏"
        reopened.recover_bound_events()
        assert reopened.events(1)[0]["status"] == "processing"
        # No live process may be displaced, even if multiple servers open the same store.
        reopened._conn.execute("UPDATE events SET dispatch_pid=? WHERE id=?", (2**30-1, event["id"]))
        reopened.recover_bound_events()
        recovered = reopened.claim_next("browser")
        assert recovered and recovered["id"] == event["id"]
    finally:
        reopened.close()


def test_parallel_binding_respects_capacity_and_accepts_duplicate(tmp_path):
    db = tmp_path / "parallel.db"
    stores = [TriggerStore(db), TriggerStore(db)]
    barrier = threading.Barrier(2)

    def receive(index):
        body = {"type": "page", "page_title": str(index)}
        barrier.wait()
        try:
            stores[index].bind_event("browser-dot", "browser", body, limit=1)
            return body
        except TriggerBackpressure:
            return None

    try:
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(receive, (0, 1)))
        accepted, = [result for result in responses if result]
        _, duplicate = stores[0].bind_event("browser-dot", "browser", accepted, limit=1)
        assert duplicate and len(stores[1].events()) == 1
    finally:
        for store in stores:
            store.close()
