"""A submitted draft outlives the client that sent it."""
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from test_desktop_authority import FLOW, draft_provider, project_session, service


def wait_intake(api, sid):
    end = monotonic() + 10
    while monotonic() < end:
        saved = api(f"/sessions/{sid}/messages")
        if all(not m.get("pendingWork") for m in saved["messages"]):
            return saved
        sleep(.05)
    raise AssertionError("server never acknowledged the committed message")


def submit(pid, version=1):
    return {"requestId": f"send-draft-{version}", "draftVersion": version,
            "submitDraft": {"projectId": pid, "workflowId": FLOW}}


def test_intake_reader_recovers_from_a_busy_binding_and_never_reports_an_empty_project(tmp_path):
    with service(tmp_path, draft_provider) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        path = f"/sessions/{sid}/"
        api(path + "draft", {"version": 0, "text": "求和", "defer": True})
        api(path + "messages", submit(pid))
        expected = wait_intake(api, sid)
        assert len(expected["work"]) == 1
        binding = manager.project_tasks.root / pid / "binding.json"
        read = Path.read_text
        remaining = 2

        def conflict(file, *args, **kwargs):
            nonlocal remaining
            if file == binding and remaining:
                remaining -= 1
                busy = PermissionError(13, "binding is being replaced")
                busy.winerror = 32
                raise busy
            return read(file, *args, **kwargs)

        with patch.object(Path, "read_text", conflict):
            assert api(path + "messages") == expected
            assert remaining == 0
            remaining = 100
            response = api(path + "messages", expect=503)
            assert response.get("error") and "work" not in response and remaining > 0
        assert api(path + "messages") == expected


def test_closed_during_intake_restarts_on_exact_message_without_uploading_twice(tmp_path):
    with service(tmp_path) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        session = f"/sessions/{sid}/"
        assert api("/workspace")["capabilities"]["submitDraft"]
        attachment = {"kind":"text","name":"读数.txt","text":"3\n4"}
        original = api(session+"draft", {"version":0,"text":"求和","defer":True,"attachments":[attachment]})
        command = submit(pid)
        api(session+"messages", {**command,"text":"覆盖服务端原话"}, expect=400)
        api(session+"messages", submit("different-project"), expect=409)
        api(session+"messages", submit(pid, 0), expect=409)
        # Commit the single HTTP request, then lose the service before it can dispatch.
        with patch.object(manager.project_tasks.work,"schedule_message") as scheduled:
            user = api(session+"messages", command)
            scheduled.assert_called_once_with(sid,user["id"])
        assert user["attachments"] == original["attachments"]
        assert user["pendingWork"] == {"defer":True}
        assert api(session+"draft") == {"version":2}
        api(session+"messages", {"text":"另一条消息不属于上一个需求"})
    with service(tmp_path, draft_provider) as (api, _):
        saved = wait_intake(api, sid)
        assert not saved["messages"][0].get("workError")
        proposal, = saved["work"]
        assert proposal["status"] == "ready"
        assert proposal["source"]["messageId"] == user["id"]
        assert saved["messages"][0]["attachments"] == original["attachments"]
        assert api(session+"messages", command)["id"] == user["id"]
        api(session+"messages", dict(command, draftVersion=2), expect=409)
        api(session+"messages", {"requestId":command["requestId"],"text":"求和"}, expect=409)
        assert api(session+"messages") == saved
        assert not api("/runs")["runs"]


def test_navigation_rolls_back_and_reloads_the_saved_server_state(tmp_path):
    with service(tmp_path) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        project, session = f"/projects/{pid}/navigation", f"/sessions/{sid}/navigation"
        with patch.object(manager.project_tasks.sessions, "_save", side_effect=OSError("unavailable")):
            api(session, {"action":"rename", "title":"不应保留"}, expect=503)
            api(project, {"action":"rename", "name":"不应保留"}, expect=500)
        assert api(f"/sessions/{sid}")["title"] == "新会话"
        assert api(project, {"action":"rename", "name":"读数存档"})["name"] == "读数存档"
        assert api(project, {"action":"pin"})["pinned"]
        assert api(session, {"action":"rename", "title":"正式名称"})["saved"]
        assert api(session, {"action":"archive"})["saved"]
    with service(tmp_path) as (api,_):
        item = next(p for p in api("/workspace")["projects"] if p["id"] == pid)
        assert item["pinned"] and item["name"] == "读数存档"
        assert item["sessions"][0]["archived"] and item["sessions"][0]["title"] == "正式名称"
        assert api(session, {"action":"restore"})["saved"]
        assert api(f"/sessions/{sid}")["visibility"] == "active"


def test_reading_plugins_has_no_process_or_settings_side_effect(tmp_path):
    with service(tmp_path) as (api, _), patch("forchat.trigger_http.ensure_started") as launch:
        assert api("/workspace")["capabilities"]["pluginCatalog"]
        plugins = api("/plugins/catalog/manifests")["plugins"]
        assert plugins and all(row["id"] == row["manifest"]["id"] for row in plugins)
        for row in plugins:
            assert not {"entry", "metadata", "contributes", "runtime"}.intersection(row["manifest"])
            assert set(row["settings"]) == {"trusted", "auto_execute", "grants"}
        launch.assert_not_called()


def test_discussion_never_starts_work_and_intake_failure_is_durable(tmp_path):
    with service(tmp_path) as (api, _):
        pid, sid = project_session(tmp_path, api)
        session = f"/sessions/{sid}/"
        api(session+"draft", {"version":0,"text":"只想聊一下设计","discussion":True})
        message = api(session+"messages", submit(pid))
        assert "pendingWork" not in message
        assert not api(session+"messages").get("work")
        api(session+"draft", {"version":2,"text":"交付网页"})
        api(session+"messages", submit(pid, 3))
        saved = wait_intake(api, sid)
        assert saved["messages"][-1]["workError"]
    with service(tmp_path, draft_provider) as (api, _):
        assert api(session+"messages") == saved
        assert not api("/runs")["runs"]
