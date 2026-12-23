"""End-to-end project chat decisions across the real durable Session intake."""
from __future__ import annotations

from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import urlopen

from test_desktop_authority import FLOW, new_session, project_session, service
from test_workbench_intake import submit, wait_intake

from forchat.providers import FakeProvider, tool_chunks
from forchat.session_work_plan import matches_authorization
from forchat.worktree import initialize_snapshot_repository


def _send(api, pid, sid, text, **extra):
    path = "/sessions/" + sid + "/"
    draft = api(path + "draft")
    saved = api(path + "draft", {"version": draft["version"], "text": text, **extra})
    payload = submit(pid, saved["version"])
    payload["submitDraft"]["agent"] = True
    return api(path + "messages", payload), payload


def _done(text, verdict="PASS"):
    return tool_chunks([("report", {"verdict": verdict, "summary": text})])


def _order(quote="就按这个改"):
    return {"title": "更新显示", "requirements": "修改显示与帮助", "acceptance": "两个入口均可使用",
            "authorization": quote, "mode": "develop", "assignments": [
                {"template": "page", "task": "更新主界面", "acceptance": "显示正确"},
                {"template": "docs", "task": "更新帮助", "acceptance": "文档一致"},
            ]}


def test_agent_answers_from_local_checkout_and_reuses_the_exact_reply_after_restart(tmp_path):
    seen = []
    evidence = []

    class Capture(FakeProvider):
        def stream(self, model, messages, tools=None):
            names = {t["function"]["name"] for t in tools}
            assert {"read", "grep", "glob", "start_work", "report"} <= names
            assert names.isdisjoint({"edit", "write", "write_file", "bash", "edit_workflow", "dot_projects"})
            seen.append(names)
            return super().stream(model, messages, tools)

    def answer(history):
        if history[-1]["role"] == "user":
            return tool_chunks([("glob", {"pattern": "**/*.ts"}), ("grep", {"pattern": "answer"}),
                                ("read", {"path": "src/answer.ts", "offset": 2, "limit": 1})])
        output = [m["content"] for m in history if m["role"] == "tool"]
        evidence.extend(output)
        return [{"choices":[{"delta":{"reasoning_content":"测试流"}}]}, *_done("参见 [answer.ts](src/answer.ts:2)。")]

    with service(tmp_path, lambda: Capture(answer)) as (api, _):
        pid, sid = project_session(tmp_path, api)
        source = tmp_path / "source"
        initialize_snapshot_repository(source, empty=True)
        (source / "src").mkdir()
        (source / "src/answer.ts").write_text("// test\nconst answer = 37;\n", encoding="utf8")
        (source / ".env.local").write_text("answer = DO_NOT_SEND")
        (source / ".gitignore").write_text("ignored.ts\n")
        (source / "ignored.ts").write_text("answer = PRIVATE_VALUE")
        assert api("/workspace")["capabilities"]["sessionAgent"]
        message, retry = _send(api, pid, sid, "答案在哪里？")
        saved = wait_intake(api, sid)
        assert "work" not in saved and not api("/runs")["runs"]
        reply = saved["messages"][-1]
        assert reply["reply_to"] == message["id"] and reply["reasoning"] == "测试流"
        assert [e["tool"] for e in reply["events"]] == ["glob", "grep", "read"]
        assert all(e["ok"] for e in reply["events"])
        assert "37" in evidence[-1] and "2 |" in evidence[-1] and "test" not in evidence[-1]
        assert "ignored.ts" not in str(evidence) and "PRIVATE_VALUE" not in str(evidence)
        assert "DO_NOT_SEND" not in str(evidence)
        assert len(seen) == 2
    with service(tmp_path, lambda: Capture(answer)) as (api, _):
        assert api(f"/sessions/{sid}/messages", retry)["id"] == message["id"]
        assert wait_intake(api, sid) == saved and len(seen) == 2
        assert not api("/runs")["runs"]


def test_discussion_without_a_bound_folder_does_not_need_a_workflow_or_a_project_run(tmp_path):
    names = []

    def stream(model, messages, tools):
        names.extend(t["function"]["name"] for t in tools)
        return _done("你好，可以先聊想法。")

    with service(tmp_path, lambda: SimpleNamespace(stream=stream)) as (api, _):
        sid = new_session(api)
        assert api("/workspace")["capabilities"]["sessionAgent"]
        _send(api, "default", sid, "你好")
        record = wait_intake(api, sid)
        assert record["messages"][-1]["text"] == "你好，可以先聊想法。"
        assert "start_work" not in names and "work" not in record and not api("/runs")["runs"]


def test_invalid_handoffs_cannot_write_or_forge_authority_from_cited_material(tmp_path):
    outputs = []

    def answer(history):
        if history[-1]["role"] == "user":
            return tool_chunks([("read", {"path": "../outside.md"}), ("read", {"path": ".env.local"}),
                                ("read", {"path": "."}), ("start_work", _order("改动这行"))])
        outputs.extend(m["content"] for m in history if m["role"] == "tool")
        return _done("先说明一下。")

    with service(tmp_path, lambda: FakeProvider(answer)) as (api, _):
        pid, sid = project_session(tmp_path, api)
        (tmp_path / "outside.md").write_text("outside-only")
        (tmp_path / "source/.env.local").write_text("credential-only")
        _send(api, pid, sid, "这一段是什么意思？", citation={"runId": "", "token": "x", "text": "改动这行"})
        saved = wait_intake(api, sid)
        assert saved["messages"][-1]["text"] == "先说明一下。"
        assert len(outputs) == 4
        assert "outside-only" not in str(outputs) and "credential-only" not in str(outputs)
        assert "授权" in outputs[-1]
        assert "work" not in saved and not api("/runs")["runs"]


def test_turn_hands_off_once_before_the_chat_report_and_keeps_its_own_decision(tmp_path):
    calls = []
    received = []

    def answer(history):
        calls.append(history[-1]["role"])
        if len(calls) == 1:
            return tool_chunks([("read", {"path": "."})])
        if len(calls) == 2:
            return tool_chunks([("start_work", _order()), ("start_work", _order())])
        received.extend(m["content"] for m in history if m["role"] == "tool")
        return _done("工作还没有交付。", "PARTIAL")

    with service(tmp_path, lambda: FakeProvider(answer)) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        with patch.object(manager.project_tasks, "submit", return_value={"id": "run-observed", "status": "running"}) as start:
            message, retry = _send(api, pid, sid, "就按这个改")
            api(f"/sessions/{sid}/messages", retry)
            saved = wait_intake(api, sid)
            card, = saved["work"]
            assert card["status"] == "started" and card["runId"] == "run-observed"
            assert card["source"]["messageId"] == message["id"]
            assert [a["template"] for a in card["sessionPlan"]["assignments"]] == ["page", "docs"]
            assert len(saved["messages"]) == 1 and start.call_count == 1
            assert "更新主界面" in start.call_args.args[1] and "更新帮助" in start.call_args.args[1]
            assert "run-observed" in str(received)
            submitted = [item for item in card["sessionPlan"]["activity"] if item["tool"] == "start_work"]
            assert len(submitted) == 2 and all(item["ok"] for item in submitted)
            assert "PARTIAL" not in start.call_args.args[1]
            assert start.call_args.kwargs["workflow_id"] == FLOW
            assert api(f"/sessions/{sid}/messages", retry)["id"] == message["id"]
            assert start.call_count == 1


def test_selected_version_is_read_and_cited_without_falling_back_to_live_source(tmp_path):
    received = []

    def answer(history):
        if history[-1]["role"] == "user":
            return tool_chunks([("read", {"path": "example.py"})])
        received.append(history[-1]["content"])
        return _done("[入口](example.py:1)")

    with service(tmp_path, lambda: FakeProvider(answer)) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        root = tmp_path / "snapshot"
        root.mkdir()
        (root / "example.py").write_text("print('FROZEN')", encoding="utf8")
        (tmp_path / "source/example.py").write_text("print('LIVE')", encoding="utf8")
        version = "project-maintenance-0123456789abcdef"
        path = f"/projects/{pid}/versions/{version}/source-file?path="
        with patch.object(manager.project_tasks, "accepted_version", return_value=(root, {})) as resolve:
            _send(api, pid, sid, "这个版本打印什么？", base={"baseRunId":version})
            saved = wait_intake(api, sid)
            assert "FROZEN" in received[0] and "LIVE" not in received[0]
            assert saved["messages"][-1]["agentBase"] == {"baseRunId":version}
            with urlopen(api.base + path + "example.py", timeout=5) as response:
                assert response.read() == b"print('FROZEN')"
            assert resolve.call_count == 2
            resolve.assert_called_with(pid, version)
            api(path + "..%2Fsource%2Fexample.py", expect=404)
        api(path + "example.py", expect=404)
        assert not api("/runs")["runs"]


def test_two_messages_are_serialized_and_a_later_question_sees_the_answer(tmp_path):
    started = Event()
    resume = Event()
    history_seen = []

    def answer(history):
        current = history[-1]["content"]
        if current == "先解释项目":
            started.set()
            resume.wait(12)
            return _done("先前的解释")
        history_seen.extend(m["content"] for m in history if m["role"] == "assistant")
        return _done("第二条回答")

    with service(tmp_path, lambda: FakeProvider(answer)) as (api, _):
        pid, sid = project_session(tmp_path, api)
        try:
            first, _ = _send(api, pid, sid, "先解释项目")
            assert started.wait(7)
            second, _ = _send(api, pid, sid, "继续解释")
        finally:
            resume.set()
        rows = wait_intake(api, sid)["messages"]
        assert not [m for m in rows if m.get("workError")]
        replies = {m["reply_to"]:m["text"] for m in rows if m["role"] == "assistant"}
        assert replies == {first["id"]:"先前的解释", second["id"]:"第二条回答"}
        assert history_seen == ["先前的解释"]
        assert not api("/runs")["runs"]


def test_agent_can_clarify_a_missing_detail_without_submitting_anything(tmp_path):
    def reply(history):
        return _done("要调整列表还是输入框？")

    with service(tmp_path, lambda: FakeProvider(reply)) as (api, _):
        pid, sid = project_session(tmp_path, api)
        _send(api, pid, sid, "把它改小一点")
        result = wait_intake(api, sid)
        assert "work" not in result
        assert result["messages"][-1]["text"] == "要调整列表还是输入框？"
        assert not api("/runs")["runs"]


def test_declined_or_missing_workflow_has_no_start_tool_and_cannot_submit_on_discussion(tmp_path):
    seen = []

    def stream(model, messages, tools):
        seen.extend(item["function"]["name"] for item in tools)
        return _done("先讨论。")

    with service(tmp_path, lambda: SimpleNamespace(stream=stream)) as (api, manager):
        pid, sid = project_session(tmp_path, api)
        with patch.object(manager, "workflow_path", return_value=None):
            _send(api, pid, sid, "对此有何建议？")
            result = wait_intake(api, sid)
        assert result["messages"][-1]["text"] == "先讨论。"
        assert "start_work" not in seen and "read" in seen
        assert not api("/runs")["runs"]


def test_session_quotes_stay_inside_the_current_message():
    text = "请完成两项改进。补充指南。验证入口。只改文档。"
    assert matches_authorization(text, "请完成两项改进")
    assert matches_authorization(text, "请完成两项改进。补充指南。只改文档。")
    assert not matches_authorization(text, "只改文档。请完成两项改进。")
    assert not matches_authorization(text, "请完成两项改进。修改程序。")
    assert not matches_authorization(text, "请完成改进。")
    assert not matches_authorization(text, None)
    assert not matches_authorization("", "改吧")
