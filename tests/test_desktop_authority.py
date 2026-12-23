"""HTTP behavior observed by the desktop, including service and browser restarts."""
import json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from forchat.providers import FakeProvider
from forchat.server import RunManager, _make_handler
from forchat.tool_bridge import build
from forchat.workflow_registry import WorkflowRegistry

WORKFLOWS = Path(__file__).resolve().parents[1] / "examples/workflows"
FLOW = "requirement-driven"


@contextmanager
def service(root, provider=None):
    manager = RunManager(root / ".runs", WORKFLOWS, provider or (lambda: FakeProvider([])),
                         external_tools_factory=build,
                         workflow_registry=WorkflowRegistry(builtin_root=WORKFLOWS, installed_root=root / "installed"))
    handler = _make_handler(manager)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def call(path, body=None, *, expect=None, method=None, headers=None):
            raw = None if body is None else json.dumps(body).encode()
            req = Request(f"http://127.0.0.1:{server.server_port}{path}", raw, method=method,
                          headers={"Content-Type": "application/json", **(headers or {})})
            try:
                resp = urlopen(req, timeout=25)
            except HTTPError as exc:
                assert expect == exc.code, (path, exc.code, exc.read()[:300])
                resp = exc
            with resp:
                if expect is not None:
                    assert resp.code == expect, (path, resp.code)
                return json.loads(resp.read())

        try:
            call.base = f"http://127.0.0.1:{server.server_port}"
            yield call, manager
        finally:
            server.shutdown()
            handler.stop_triggers()
            thread.join(5)


def new_session(api, project=None):
    return api("/sessions", {"title": "新会话", "workflow_id": FLOW,
                             **({"project_id": project["id"], "project_name": project["name"]} if project else {})})["id"]


def test_unsubmitted_input_and_message_replay_are_owned_by_the_service(tmp_path):
    draft = {"version": 0, "text": "为两次测量求和", "defer": True,
             "attachments": [{"kind": "text", "name": "readings.txt", "text": "3\n4"}]}
    with service(tmp_path) as (api, _):
        path = "/sessions/" + new_session(api)
        other = "/sessions/" + new_session(api)
        saved = api(path + "/draft", draft)
        assert saved["version"] == 1
        api(path + "/draft", dict(draft, text="用过期窗口覆盖"), expect=409)
        assert not api(path + "/messages")["messages"]
    request = {"text": draft["text"], "role": "user", "attachments": draft["attachments"],
               "requestId": "user-message-1", "draftVersion": 1}
    with service(tmp_path) as (api, _):
        restored = api(path + "/draft")
        assert restored["text"] == draft["text"] and restored["defer"]
        assert restored["attachments"][0]["text"] == "3\n4"
        assert api(other + "/draft")["version"] == 0
        api(path + "/messages", dict(request, draftVersion=0), expect=409)
        message = api(path + "/messages", request)
        assert api(path + "/draft") == {"version": 2}
    with service(tmp_path) as (api, _):
        assert api(path + "/messages", request)["id"] == message["id"]
        api(path + "/messages", dict(request, text="changed"), expect=409)
        history = api(path + "/messages")["messages"]
        assert len(history) == 1 and history[0]["attachments"] == message["attachments"]
        assert api(path + "/draft") == {"version": 2}


def draft_provider():
    def respond(messages):
        draft = {"status":"ready", "title":"读数", "requirements":"合计 3 与 4", "acceptance":"合计 7",
                 "attachmentIds":[]}
        return [{"choices":[{"delta":{"content":json.dumps(draft)}}]}]
    return FakeProvider(respond)


def project_session(tmp_path, api):
    path = tmp_path / "source"
    path.mkdir()
    project = api("/projects", {"name": "读数", "source":str(path), "mode":"empty"})
    return project["id"], new_session(api, project)


def propose(api, pid, sid, description="做个读数看板", **extra):
    message = api(f"/sessions/{sid}/messages", {"text": description})
    request = {"sessionId":sid, "messageId":message["id"], "baseMode":"working-directory", "baseRunId":None,
               "persist":True, **extra}
    return api(f"/projects/{pid}/task-draft", request)["work"]


def test_saved_proposal_keeps_its_source_after_later_messages_and_restart(tmp_path):
    with service(tmp_path, draft_provider) as (api, _):
        pid, sid = project_session(tmp_path, api)
        work = propose(api, pid, sid)
        assert work["status"] == "ready"
        old_id = work["id"]
        edit = {"action":"save", "workId":old_id, "revision":work["revision"], "title":"新读数",
                "requirements":"只读展示", "acceptance":"合计 7", "attachmentIds":[], **work["base"]}
        saved = api(f"/projects/{pid}/task-draft", edit)["work"]
        assert saved["revision"] == 2
        api(f"/projects/{pid}/task-draft", edit, expect=409)
        api(f"/sessions/{sid}/messages", {"text":"另一件事"})
    with service(tmp_path) as (api, _):
        record, = api(f"/sessions/{sid}/messages")["work"]
        assert record["id"] == old_id and record["title"] == "新读数"
        assert record["source"] == work["source"]
        assert record["requirements"] == "只读展示"
        assert record["workflow"]["id"] == FLOW
        assert api(f"/sessions/{new_session(api)}/messages").get("work",[]) == []
        item = next(row for row in api(f"/projects/{pid}/requirements")["requirements"] if row["id"] == old_id)
        assert item["status"] == "proposed" and not item["runIds"]
        api(f"/projects/{pid}/task-start", {"workId":old_id,"revision":1}, expect=409)
        receipt = api(f"/projects/{pid}/task-start", {"workId":old_id,"revision":2})
        assert receipt["id"] and receipt["workflow_id"] == FLOW
        def sessions_by_id():
            project = next(row for row in api("/workspace")["projects"] if row["id"] == pid)
            return {s["id"]: s for s in project["sessions"]}
        journal = receipt["session_id"]
        assert sessions_by_id()[journal]["archiveOnly"]
        assert not sessions_by_id()[sid].get("archiveOnly")
        api(f"/sessions/{journal}/draft", {"version":0, "text":"保留这条草稿"})
        assert not sessions_by_id()[journal].get("archiveOnly")
        api(f"/sessions/{journal}/messages", {"text":"此处包含用户自己的对话"})
        assert not sessions_by_id()[journal].get("archiveOnly")
        replay = api(f"/projects/{pid}/task-start", {"workId":old_id,"revision":2})
        assert replay["id"] == receipt["id"]
        submitted, = api(f"/sessions/{sid}/messages")["work"]
        assert submitted["status"] == "started" and submitted["runId"] == receipt["id"]
        assert submitted["source"]["messageId"] == work["source"]["messageId"]


def test_same_project_work_queues_once_and_can_be_cancelled(tmp_path):
    import time
    from threading import Event

    from forchat.providers import tool_chunks

    waiting, release = Event(), Event()

    def factory():
        def respond(messages):
            if '你的 worker id 是' not in messages[0]["content"]:
                return [{"choices":[{"delta":{"content":json.dumps({
                    "status":"ready","title":"统计","requirements":"统计","acceptance":"汇总","attachmentIds":[]})}}]}]
            waiting.set()
            release.wait(30)
            return tool_chunks([("report", {"verdict":"FAIL","summary":"模拟缺陷"})])
        return FakeProvider(respond)

    with service(tmp_path, factory) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        peer = new_session(api, {"id":pid,"name":"读数"})
        start_path = f"/projects/{pid}/task-start"

        def start(work, follow=False):
            return api(start_path, {"workId":work["id"],"revision":work["revision"],"followPrevious":follow})
        try:
            first = start(propose(api,pid,sid))
            assert waiting.wait(10)
            second = propose(api,pid,peer,"B")
            accepted = start(second)
            assert accepted["queued"] and "id" not in accepted
            assert start(second) == accepted
            third = propose(api,pid,peer,"C")
            assert start(third)["position"] == 2
            board = api("/workspace")
            project = next(p for p in board["projects"] if p["id"] == pid)
            assert len(project["maintenance"]["queue"]) == 2
            deleted = api(f"/projects/{pid}/task-draft", {"action":"cancel","workId":third["id"],
                                                        "revision":third["revision"]})
            assert deleted["work"]["status"] == "cancelled"
            assert manager.status(first["id"])["alive"]
            assert len(project["runs"]) == 1
        finally:
            release.set()
        deadline = time.monotonic() + 20
        while time.monotonic()<deadline:
            saved = api(f"/sessions/{peer}/messages")["work"]
            if saved[0]["status"] == "started" and not manager.status(saved[0]["runId"])["alive"]:
                break
            time.sleep(.2)
        assert saved[0]["status"] == "started", saved
        assert saved[0]["runId"] != first["id"]
        assert start(second)["id"] == saved[0]["runId"]
        assert saved[1]["status"] == "cancelled"
        assert len(list((tmp_path / ".runs").glob("project-maintenance-*"))) == 2


def test_review_is_bound_to_published_snapshot_and_feedback_is_a_new_work(tmp_path):
    import shutil
    import sys
    import time

    import pytest
    from test_requirement_driven import _responder, _scenario

    if sys.platform != "win32" or not shutil.which("git"):
        pytest.skip("Needs project isolation and Git")
    script = _responder(_scenario(False))

    def respond(messages):
        if "你的 worker id 是" in messages[0]["content"]:
            return script(messages)
        return [{"choices":[{"delta":{"content":json.dumps({"status":"ready","title":"读数",
                    "requirements":"合计两次读数","acceptance":"合计 7","attachmentIds":[]})}}]}]

    with service(tmp_path, lambda: FakeProvider(respond)) as (api, manager):
        pid,sid=project_session(tmp_path,api)
        work=propose(api,pid,sid)
        rid=api(f"/projects/{pid}/task-start",{"workId":work["id"],"revision":work["revision"]})["id"]
        deadline=time.monotonic()+120
        while time.monotonic()<deadline and manager.status(rid)["alive"]:
            time.sleep(.2)
        assert manager.status(rid)["status"]=="done"
        versions=api(f"/projects/{pid}/versions")["versions"]
        published=next(row for row in versions if row.get("kind")=="accepted" and row["runId"]==rid)
        action=f"/projects/{pid}/runs/{rid}/review"
        api(action,{"snapshotSha256":"0"*64},expect=409)
        request={"snapshotSha256":published["snapshotSha256"]}
        approval=api(action,request)
        assert approval==api(action,request)
        assert approval["status"]=="approved"
    with service(tmp_path, draft_provider) as (api, _):
        project=next(row for row in api("/workspace")["projects"] if row["id"]==pid)
        assert project["maintenance"]["acceptedRunId"]==rid
        assert project["runs"][0]["humanReview"]==approval
        msg=api(f"/sessions/{sid}/messages",{"text":"再增加最高读数"})
        body={"sessionId":sid,"messageId":msg["id"],"baseRunId":rid,"persist":True,"revisionOf":rid}
        proposal=api(f"/projects/{pid}/task-draft",body)["work"]
        assert proposal["id"]!=work["id"] and proposal["revisionOf"]==rid
        assert proposal["base"]=={"baseRunId":rid}
        assert api(f"/projects/{pid}/versions")["versions"][0]["runId"]==rid
        nodes = api(f"/runs/{rid}/graph?timeline=1")["nodes"]
        by_id = {n["id"]:n for n in nodes}
        assert by_id["n001-root"]["workId"] == "root"
        assert by_id["n002-work"]["workId"] == "root/summary"
        inspection = by_id["n005-reviewer"]
        assert inspection["workKind"] == "inspection" and inspection["reviewOf"] == "n001-root"
        assert inspection["workId"].startswith("root/@review-")
        source = {"runId":rid,"workerId":"n002-work","delivery":1}
        msg=api(f"/sessions/{sid}/messages",{"text":"在总览下新增导出"})
        child={"sessionId":sid,"messageId":msg["id"],"baseRunId":rid,"persist":True}
        for target in (dict(source,delivery=2),dict(source,workerId="n005-reviewer")):
            api(f"/projects/{pid}/task-draft",{**child,"parentWork":target},expect=409)
        sub=api(f"/projects/{pid}/task-draft",{**child,"parentWork":source})["work"]
        assert sub["parentWork"]==source
        assert next(row for row in api(f"/projects/{pid}/requirements")["requirements"]
                    if row["id"]==sub["id"])["parentWork"]==source


def test_targeted_input_is_recorded_once_for_the_requested_worker(tmp_path):
    from test_continuation_inputs import close, inflight
    with service(tmp_path) as (api,manager):
        rid="targeted-input"
        runtime,root,peer=inflight(manager.runs_root/rid)
        manager._runtimes[rid]=runtime
        try:
            endpoint=f"/runs/{rid}/message"
            payload={"worker_id":peer.id,"delivery":peer.delivery,"text":"补一项导出测试","requestId":"test-target-1"}
            api(endpoint,{**payload,"delivery":9},expect=409)
            api(f"/runs/{rid}/workers/{peer.id}/stop",{"delivery":9},expect=409)
            api(f"/runs/{rid}/workers/{peer.id}/replace",{"delivery":9},expect=409)
            receipt=api(endpoint,payload,expect=202)
            assert receipt["worker_id"]==peer.id
            assert api(endpoint,payload)==receipt
            assert not runtime._mailbox_size(root.id)
            assert runtime._mailbox_size(peer.id)==1
            assert next(r for r in api(f"/runs/{rid}/graph?timeline=1")["timeline"]
                        if r["type"]=="user_steering_queued")["worker_id"]==peer.id
        finally:
            del manager._runtimes[rid]
            close(runtime)
