"""Only provider-supplied session output belongs to a conversation turn."""
import json
from threading import Event
from types import SimpleNamespace

from test_desktop_authority import draft_provider, new_session, project_session, propose, service
from test_workbench_intake import submit, wait_intake

from forchat.project_conversation_json import SessionThinking, project_conversation_json
from forchat.secrets_runtime import secret_scope


def _packet(**fields):
    return {"choices": [{"delta": fields}]}


def test_session_reports_chunk_progress_then_saved_thinking_on_exact_source_after_restart(tmp_path):
    received, finish = Event(), Event()
    prompts = []
    sample = "端点示例片段甲"

    def stream(model, messages, tools):
        prompts.append(messages)
        assert tools is None
        yield _packet(reasoning_content=sample)
        received.set()
        assert finish.wait(15)
        yield _packet(reasoning_content="乙", content='{"status":"needs_input",')
        yield _packet(content='"question":"读取哪一列？"}')

    with service(tmp_path, lambda: SimpleNamespace(stream=stream)) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        sibling = new_session(api, {"id": pid, "name": "读数"})
        path = f"/sessions/{sid}/"
        api(path + "draft", {"version": 0, "text": "求和"})
        msg = api(path + "messages", submit(pid))
        try:
            assert received.wait(10)
            workspace = api("/workspace")
            assert sample not in json.dumps(workspace, ensure_ascii=False)
            project = next(p for p in workspace["projects"] if p["id"] == pid)
            rows = {s["id"]: s for s in project["sessions"]}
            assert rows[sid]["thinkingRevision"] > 0
            assert "thinkingRevision" not in rows[sibling]
            live, = api(path + "messages")["messages"]
            assert live["id"] == msg["id"] and live["workReasoning"] == sample
            assert sample not in str(api(f"/sessions/{sibling}/messages"))
            assert api(path + "messages", submit(pid))["id"] == msg["id"]
            assert len(prompts) == 1
        finally:
            finish.set()
        saved = wait_intake(api, sid)
        card, = saved["work"]
        assert card["reasoning"] == sample + "乙"
        assert card["source"]["messageId"] == msg["id"]
        assert card["status"] == "needs_input" and card["question"] == "读取哪一列？"
        assert "workReasoning" not in saved["messages"][0]
        assert sample not in str(manager.project_tasks.work.list(pid))
        assert sample not in str(api("/workspace"))
        assert not api("/runs")["runs"]

    with service(tmp_path, lambda: SimpleNamespace(stream=stream)) as (api, _):
        assert api(path + "messages") == saved
        follow = propose(api, pid, sid, "读取第一列")
        assert follow["reasoning"] == sample + "乙"
        assert sample not in str(prompts[-1])
        assert sample not in str(api(f"/sessions/{sibling}/messages"))


def test_stream_does_not_interpret_content_as_thought_or_leak_split_keys():
    buffer = SessionThinking()
    provider = SimpleNamespace(inner=SimpleNamespace(api_key="test-credential-789"))
    with secret_scope({"other": "private-value"}):
        buffer.collect("输出 test-creden", provider)
        assert buffer.text(streaming=True) == "输出"
        buffer.collect("tial-789 priv", provider)
        assert buffer.text(streaming=True) == "输出 «redacted»"
        buffer.collect("ate-value", provider)
    assert buffer.text() == "输出 «redacted» «redacted»"
    provider.stream = lambda *args: iter([_packet(reasoning_content="独立片段", content='{"ok":true}')])
    assert project_conversation_json(provider, "m", "p", {}) == {"ok": True}
    assert project_conversation_json(provider, "m", "p", {}, thinking=buffer) == {"ok": True}
    assert buffer.text().endswith("独立片段")


def test_no_provider_thought_is_not_synthesized_and_failed_submission_keeps_actual_output(tmp_path):
    def stream(*args):
        yield _packet(reasoning_content="模拟中断前的片段")
        raise RuntimeError("connection failed")

    with service(tmp_path, lambda: SimpleNamespace(stream=stream)) as (api, _):
        pid, sid = project_session(tmp_path, api)
        path = f"/sessions/{sid}/"
        api(path + "draft", {"version": 0, "text": "求和"})
        api(path + "messages", submit(pid))
        failed = wait_intake(api, sid)["messages"][0]
        assert failed["workError"] and failed["workReasoning"] == "模拟中断前的片段"
    with service(tmp_path, draft_provider) as (api, _):
        assert api(path + "messages")["messages"][0] == failed
        draft = propose(api, pid, sid)
        assert "reasoning" not in draft
        assert "reasoning" not in api(path + "messages")["work"][0]
