"""Real service, Chromium, Git and two project conversations. The model is deterministic."""
import json
import shutil
import sys
from threading import Event
from time import monotonic, sleep

import pytest
from test_desktop_authority import new_session, project_session, service
from test_requirement_driven import (
    _case,
    _collect,
    _dispatch,
    _report,
    _responder,
    _scope,
    _write_and_commit,
)

from forchat.providers import FakeProvider, tool_chunks
from forchat.tools.page_layout import _launch
from forchat.ui_assets import ui_root


def scripts(label, prior):
    name = "panel"
    page = f'<main><button onclick="this.textContent=7">{label}</button></main>'
    files = {
        "index.html":page,
        "test_panel.py": (f"from pathlib import Path\nassert '{label}' in Path('index.html').read_text()\n"
                          + ("assert Path('v1.txt').read_text() == 'first'\n" if prior else "")),
    }
    if not prior:
        files["v1.txt"]="first"
    scope = _scope(name, "index.html", "v1.txt")
    return {
        "n001-root":[[("spawn_batch",{"children":[_dispatch(name)]})],[_collect("n002-work")],
                     [("run_checks",{"check_scope":scope,"acceptance_cases":[_case(name)]})],
                     [("spawn_batch",{"children":[{"template":"reviewer","task":"Inspect."}],"wait":True})],
                     [_report(name)]],
        "n002-work":[_write_and_commit(name,files),[("run_checks",{"check_scope":scope})],[_report(name)]],
        "n003-reviewer":[[("run_checks",{})],[_report(name)]],
    }


@pytest.mark.skipif(sys.platform!="win32" or not shutil.which("git") or not (ui_root()/"index.html").is_file(),
                    reason="requires a built desktop workbench, Windows project isolation and Git")
def test_two_chats_preserve_queued_work_without_any_window(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    waiting, release = Event(), Event()
    preparing, proceed = Event(), Event()

    def factory():
        runner = None
        def answer(history):
            nonlocal runner
            if "start_work" in history[0]["content"]:
                latest = next(m["content"] for m in reversed(history) if m["role"] == "user")
                title = "follow-up" if "第二次读数" in latest else "first"
                if history[-1]["role"] == "user":
                    if title == "first":
                        preparing.set()
                        proceed.wait(25)
                    return [{"choices":[{"delta":{"reasoning_content":"主会话测试片段 " + title}}]},
                            *tool_chunks([("read", {"path": "."})])]
                if "方案已接收" in history[-1]["content"]:
                    return tool_chunks([("report", {"verdict": "PASS", "summary":"交接读数看板。" })])
                return tool_chunks([("start_work", {
                    "authorization": latest, "title": title, "requirements": title, "acceptance": "show readings",
                    "mode": "develop", "assignments": [
                        {"template":"work","task":"读数看板","acceptance":"show readings"},
                    ],
                })])
            assert "主会话测试片段" not in json.dumps(history,ensure_ascii=False)
            if runner is None:
                later="follow-up" in json.dumps(history)
                runner = _responder(scripts("second" if later else "first",later))
                if not later:
                    waiting.set()
                    release.wait(60)
            return runner(history)
        return FakeProvider(answer)

    with pw.sync_playwright() as driver:
        browser=_launch(driver)
        try:
            with service(tmp_path,factory) as (api,manager):
                pid,sid=project_session(tmp_path,api)
                peer=new_session(api,{"id":pid,"name":"读数"})
                def chat(session):
                    page=browser.new_page(locale="zh-CN")
                    page.set_default_timeout(15000)
                    page.goto(f"{api.base}/ui/?project={pid}&session={session}")
                    return page
                def send(page,text):
                    page.get_by_role("textbox",name="会话输入框").fill(text)
                    page.get_by_role("button",name="发送消息",exact=True).click()
                try:
                    first=chat(sid)
                    with first.expect_response(lambda response: response.url.endswith("/messages")
                                               and response.request.method == "POST") as posted:
                        send(first,"第一次读数")
                    assert posted.value.status == 201
                    assert set(posted.value.request.post_data_json) == {"submitDraft","draftVersion","requestId"}
                    assert posted.value.request.post_data_json["submitDraft"]["agent"] is True
                    assert preparing.wait(10)
                    first.close()
                    assert not browser.contexts
                    proceed.set()
                    assert waiting.wait(18),api(f"/sessions/{sid}/messages")
                    second=chat(peer)
                    send(second,"第二次读数")
                    second.get_by_role("button",name="撤回排队").wait_for()
                    second.reload()
                    second.get_by_role("button",name="撤回排队").wait_for()
                    second.locator(".fc-thinking summary").click()
                    assert second.locator(".fc-thinking-body").inner_text()=="主会话测试片段 follow-up"
                    snapshot=api("/workspace")
                    assert "主会话测试片段" not in str(snapshot)
                    assert api(f"/sessions/{peer}/messages")["work"][0]["sessionPlan"]["mode"] == "develop"
                    record=next(p for p in snapshot["projects"] if p["id"]==pid)
                    assert len(record["maintenance"]["queue"])==1
                    assert len(record["runs"])==1
                    second.close()
                finally:
                    proceed.set()
                    release.set()
                deadline=monotonic()+110
                while monotonic()<deadline:
                    state=manager.project_tasks.binding(pid)
                    assert not state.get("last_rejection"), state
                    if len(manager.project_tasks.versions(pid))==2 and not state["active_run_id"]:
                        break
                    sleep(.25)
                versions=manager.project_tasks.versions(pid)
                assert len(versions)==2, state
                assert versions[1]["base_run_id"]==versions[0]["run_id"]
                rid=versions[1]["run_id"]
            with service(tmp_path) as (api,_):
                again=chat(peer)
                again.locator(".fc-thinking summary").click()
                assert again.locator(".fc-thinking-body").inner_text()=="主会话测试片段 follow-up"
                assert api(f"/sessions/{sid}/messages")["work"][0]["reasoning"]=="主会话测试片段 first"
                again.get_by_role("button",name="交付证据",exact=True).first.click()
                again.get_by_role("button",name="网页预览",exact=True).click()
                frame=again.frame_locator('iframe[title="已验版本 V2"]')
                frame.get_by_text("second",exact=True).click()
                frame.get_by_text("7",exact=True).wait_for()
                assert not frame.locator("body").evaluate("()=>!!window.forchat")
                assert not frame.locator("body").evaluate("()=>{try{return !!parent.document}catch{return false}}")
                assert again.evaluate("async()=>[sessionStorage.length,(await indexedDB.databases()).length]")==[0,0]
                assert "第二次读数" not in again.evaluate("()=>JSON.stringify(localStorage)")
                again.get_by_role("button",name="停止预览").click()
                again.get_by_role("button",name="本次交付").click()
                again.get_by_role("button",name="验收通过",exact=True).click()
                again.get_by_text("用户已验收",exact=True).first.wait_for()
                assert next(p for p in api("/workspace")["projects"] if p["id"]==pid)["maintenance"]["acceptedRunId"]==rid
        finally:
            browser.close()


@pytest.mark.skipif(sys.platform!="win32" or not (ui_root()/"index.html").is_file(),
                    reason="requires a built desktop workbench and a Windows browser")
def test_create_evaluate_enable_and_restore_workflow_from_desktop(tmp_path):
    from forchat.providers import tool_chunks

    pw = pytest.importorskip("playwright.sync_api")
    def answer(_):
        return tool_chunks([("write_file", {"path":"result.txt", "content":"hello\n"}),
                            ("report", {"verdict":"PASS", "summary":"result.txt"})])

    with service(tmp_path, lambda: FakeProvider(answer)) as (api, _), pw.sync_playwright() as driver:
        browser = _launch(driver)
        try:
            page = browser.new_page(locale="zh-CN")
            page.set_default_timeout(18000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("response", lambda reply: errors.append(reply.url) if reply.status >= 400
                    and not reply.url.endswith("/favicon.ico") else None)
            def button(name):
                return page.get_by_role("button",name=name,exact=True)
            page.goto(api.base+"/ui/?workflow=requirement-driven")
            button("新建工作流").click()
            page.get_by_label("工作流名称",exact=True).fill("服务端验收小组")
            page.get_by_label("工作流 ID",exact=True).fill("journey-workflow")
            page.get_by_label("起始定义",exact=True).select_option("starter")
            page.get_by_label("入口指令",exact=True).fill("检查本轮产物")
            button("保存草稿").click()
            button("启用此版本").wait_for()
            assert "服务端验收小组" in button("选择工作流").inner_text()
            path = "/workflows/journey-workflow"
            assert not api(path)["enabled"]
            button("分析与比较").click()
            button("评测记录").click()
            button("新建评测").click()
            page.get_by_label("评测范围",exact=True).select_option(label="root / hello-artifact")
            with page.expect_response(lambda r: r.url.endswith("/evaluations") and r.request.method=="POST") as result:
                button("开始评测").click()
            assert result.value.status == 202
            job = result.value.json()["id"]
            page.locator(".fe-detail .fe-meta > b",has_text="通过").first.wait_for()
            assert api(path+"/evaluations/"+job)["job"]["status"]=="passed"
            page.locator(".fe-attempt summary").first.click()
            page.locator(".fe-file").get_by_text("result.txt",exact=True).first.wait_for()
            page.goto(api.base+"/ui/?workflow=journey-workflow")
            button("启用此版本").click()
            button("停用此版本").wait_for()
            page.reload()
            button("停用此版本").wait_for()
            assert api(path)["enabled"]
            assert "服务端验收小组" not in page.evaluate("()=>JSON.stringify(localStorage)")
            assert not errors
        finally:
            browser.close()
