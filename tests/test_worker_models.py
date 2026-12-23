"""Selected model, review identity and historical records agree across the desktop API."""
from __future__ import annotations

import json
import shutil
import time
from copy import deepcopy
from pathlib import Path

import pytest
from test_desktop_authority import FLOW, service
from test_requirement_driven import _responder, _scenario, _start

from forchat.primitives import EventLog
from forchat.primitives.replay import Replay
from forchat.primitives.runtime_images import vision_enabled
from forchat.primitives.worker_events import project_worker_events
from forchat.project_requirements import requirement_outline
from forchat.settings_store import SettingsStore
from forchat.worker_models import project_provider


def settings():
    return {
        "provider_updates": [
            {"id": "deepseek", "models": ["main", "fast"], "base_url": "http://127.0.0.1:7100/v1",
             "api_key": "profile-fixture-secret-one"},
            {"id": "compatible", "models": ["implement", "audit"], "base_url": "http://127.0.0.1:7200/v1",
             "api_key": "profile-fixture-secret-two"},
        ],
        "worker_models": {
            "default": "deepseek:main",
            "allowed": ["deepseek:main", "deepseek:fast", "compatible:implement", "compatible:audit"],
            "templates": {FLOW: {"work": "compatible:implement", "reviewer": "compatible:audit"}},
        },
    }


def test_provider_settings_are_atomic_and_credentials_never_follow_a_new_origin(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCHAT_VISION", raising=False)
    store = SettingsStore(tmp_path / "settings.json")
    assert store.public()["vision"] and vision_enabled()
    saved = store.save(settings())
    assert "profile-fixture-secret" not in json.dumps(saved)
    before = store.path.read_bytes()
    with pytest.raises(ValueError, match="密钥"):
        store.save({"chat_provider": {"id": "compatible", "base_url": "http://localhost:7500/v1"}})
    with pytest.raises(ValueError, match="另一个窗口"):
        store.save({"model_revision": "stale", "worker_models": settings()["worker_models"]})
    with pytest.raises(ValueError, match="模板"):
        store.save({"worker_models": {**saved["worker_models"], "templates": {FLOW: {"work": "missing"}}}})
    assert store.path.read_bytes() == before
    flow = type("Workflow", (), {"name": FLOW})()
    plan = store.run_models(flow)
    snap = plan.snapshot()
    assert "profile-fixture-secret" not in json.dumps(snap) and "http:" not in json.dumps(snap)
    assert plan.select("work").model == "implement"
    assert plan.select("work", "deepseek:fast").model == "fast"
    with pytest.raises(ValueError, match="未在本轮启用"):
        plan.select("work", "compatible:unknown")
    store.save({"chat_provider": {"id": "compatible", "base_url": "http://localhost:7500/v1",
                                  "api_key": "new-local-endpoint-key"}})
    assert plan.select("work").provider.inner.base_url == "http://127.0.0.1:7200/v1"
    with pytest.raises(ValueError, match="地址与运行启动时不同"):
        store.run_models(flow, snapshot=snap)
    fresh = SettingsStore(store.path)
    assert fresh.run_models(flow).select("work").provider.inner.base_url == "http://localhost:7500/v1"
    monkeypatch.setenv("FORCHAT_VISION", "0")
    assert not vision_enabled() and not fresh.public()["vision"]


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git")
def test_same_run_template_override_and_review_child(tmp_path):
    scripts = _scenario(False)
    scripts["n002-work"][0][0][1]["children"][1]["model"] = "deepseek:fast"
    respond = _responder(scripts)
    observed = {}
    declarations = []
    initial = settings()

    class TestStream:
        def __init__(self, model):
            self.model = model

        def bind_provider(self, provider):
            self.provider = provider

        def __call__(self, messages, tools, stop_event):
            import re

            worker = re.search(r"你的 worker id 是 (n\d+-\w+)", messages[0]["content"])[1]
            observed.setdefault(worker, set()).add((self.model, self.provider.name))
            if worker == "n003-work" and len(observed[worker]) == 1:
                api("/settings", {"worker_models": {**initial["worker_models"], "templates": {}}})
            for tool in tools:
                if tool["function"]["name"] == "dispatch":
                    item = tool["function"]["parameters"]["properties"]["children"]["items"]
                    declarations.append(item["properties"]["model"]["enum"])
            return respond(messages)

    with service(tmp_path) as (api, manager):
        manager.project_stream_factory = TestStream
        api("/settings", initial)
        provider, selected = project_provider(manager)
        assert selected == "main" and provider.inner.name == "deepseek"
        project = tmp_path / "folder"
        project.mkdir()
        tasks = manager.project_tasks
        store = tasks.sessions
        pid = store.create_project("project")["id"]
        tasks.bind(pid, str(project))
        sid = store.create("case", pid, "project", workflow_id=FLOW)["id"]
        mid = store.add_message(sid, "user", "Sum two readings.")["id"]
        run = _start(tasks, pid, {
            "requestId": "route-test", "title": "Readings", "requirements": "Sum two readings.",
            "acceptance": "Show the total", "baseMode": "working-directory", "baseRunId": None,
            "workflowId": FLOW, "source": {"sessionId": sid, "messageId": mid, "attachmentIds": []},
        })
        rid = run["id"]
        try:
            start = time.monotonic()
            while manager._queued_state(rid) and time.monotonic() - start < 120:
                time.sleep(.2)
            graph = api("/runs/" + rid + "/graph?timeline=1")
            assert graph["delivery"]["verdict"] == "PASS"
            assert graph["workCounts"] == {"product": 4, "inspection": 1}
            nodes = {n["id"]: n for n in graph["nodes"]}
            reviewer = nodes["n005-reviewer"]
            assert reviewer["workKind"] == "inspection" and reviewer["reviewOf"] == "n001-root"
            assert reviewer["workId"].startswith("root/@review-")
            assert nodes["n004-work"]["workId"] == "root/summary/total"
            assert observed == {
                "n001-root": {("main", "deepseek")}, "n002-work": {("implement", "compatible")},
                "n003-work": {("implement", "compatible")}, "n004-work": {("fast", "deepseek")},
                "n005-reviewer": {("audit", "compatible")},
            }
            assert declarations and all(o == initial["worker_models"]["allowed"] for o in declarations)
            events = list(EventLog.iter_existing(Path(run["run_dir"])))
            assert "profile-fixture-secret" not in str(events)
            for event in events:
                if event["type"] == "worker_usage":
                    assert (event["model"], event["provider_id"]) in observed[event["worker_id"]]
            call = next(row for row in graph["timeline"] if row["type"] == "tool_call" and row["tool"] == "bash")
            details = api(f"/runs/{rid}/workers/{call['worker_id']}/history?view=trace&index={call['traceIndex']}")
            assert details["event"]["ts"] == call["ts"] and details["event"]["arguments"]["command"]
            assert details["fullTool"]
            old = deepcopy(events)
            for e in old:
                if e.get("worker_id") == "n005-reviewer":
                    (e.get("dispatch_preflight") or {}).pop("review_work_id", None)
            legacy = Replay.graph_view(project_worker_events(old))
            prior = next(n for n in legacy["nodes"] if n["id"] == "n005-reviewer")
            assert "workId" not in prior and prior["reviewOf"] == "n001-root"
        finally:
            if manager._queued_state(rid):
                manager.stop(rid)


def test_related_requirements_follow_the_explicit_run_only():
    parent = {"id": "parent", "runIds": ["a"]}
    first = {"id": "child", "runIds": ["b"], "parentWork": {"runId": "a"}}
    second = {"id": "grandchild", "runIds": [], "parentWork": {"runId": "b"}}
    linked = list(requirement_outline([second, first, parent], [parent, first]))
    assert [(r["id"], r.get("outlineDepth", 0)) for r in linked] == [
        ("parent", 0), ("child", 1), ("grandchild", 2),
    ]
    other = {"id": "other", "runIds": ["a"]}
    rows = [first, other, parent]
    assert list(requirement_outline(rows, rows)) == rows
