"""A page pick is a scoped, non-executing citation in the existing server draft."""
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from test_desktop_authority import project_session, service
from test_workbench_intake import submit

from forchat.input_snapshot import tree_sha256
from forchat.project_state import write_project_state
from forchat.session_store import SessionStore
from forchat.tools.page_layout import _launch
from forchat.ui_assets import WORKBENCH, ui_root

PAGE = """<!doctype html><meta charset="utf-8"><title>页面样例</title>
<style>body{margin:0;font:16px/1.6 sans-serif} button{width:156px;height:44px;background:#236853;color:white}
section{padding:30px;display:grid;gap:14px}footer{height:900px}</style>
<section id="settings"><h1>消息通知</h1>
<button id="confirm" onclick="this.innerText='已触发'"><span>保存设置</span></button>
<input type="password" value="not-a-real-pass-456" placeholder="密码">
<textarea>textarea-private-674</textarea>
<a href="https://invalid.invalid/should-not-open">查看帮助</a></section><footer></footer>"""


def _version(tasks, project):
    run = "project-maintenance-" + "1" * 16
    root = tasks._directory(project)
    source = root / "versions" / run
    source.mkdir(parents=True)
    (source / "index.html").write_text(PAGE,encoding="utf-8")
    digest = tree_sha256(source)
    row = {"run_id": run, "number": 1, "accepted_sha256": digest, "base_run_id": None,
           "summary": "测试版本", "checks": [], "accepted_at": time.time(), "artifacts": []}
    write_project_state(root / "binding.json", {
        "source":str(Path(tasks.sessions.root).parent/"source"),
        "accepted_run_id": run, "accepted_sha256": digest, "versions":[row],
    })
    return run


def wait_for_draft(api, sid, selector):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        current = api(f"/sessions/{sid}/draft")
        if current.get("citation", {}).get("element", {}).get("selector") == selector:
            return current
        time.sleep(0.08)
    raise AssertionError("selection missing in server draft")


def test_desktop_browser_uses_an_isolated_interactive_page(tmp_path):
    root = Path(__file__).resolve().parents[1]
    if not (sys.platform == "win32" and shutil.which("node")
            and (root / "apps/desktop/node_modules/electron/dist/electron.exe").is_file()
            and (WORKBENCH / "node_modules/playwright").is_dir()
            and (ui_root() / "assets/element-probe.js").is_file()):
        pytest.skip("requires the integrated Windows desktop, Electron and workbench build")
    store = SessionStore(tmp_path / ".sessions")
    project = store.create_project("界面体验")
    pid = project["id"]
    sid = store.create("通知设置",pid,project["name"], workflow_id="requirement-driven")["id"]
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).with_name("electron_browser.cjs")),
         str(WORKBENCH), str(tmp_path), pid, sid], cwd=root, timeout=125,
        capture_output=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, (result.stdout[-500:], result.stderr[-900:])
    draft = SessionStore(tmp_path / ".sessions").get_draft(sid)
    assert draft["text"] == "这个按钮间距小一点"
    assert draft["citation"]["element"]["selector"] == "button#confirm"
    assert not any(value in str(draft) for value in ("demo-query","private-draft","private-sample"))


def test_browser_citation_is_rendered_from_validated_fields_on_submission(tmp_path):
    with service(tmp_path) as (api,manager):
        pid,sid = project_session(tmp_path,api)
        path=f"/sessions/{sid}"
        element={"source":"https://example.invalid/settings","tag":"button","label":"保存设置",
                 "selector":"button#save","x":24,"y":88,"width":140,"height":42,
                 "viewportWidth":648,"viewportHeight":720,"style":"font-size: 14px"}
        citation={"text":"保存设置","runId":"","token":"one","element":element}
        draft={"version":0,"discussion":True,"text":"帮我看看按钮","citation":citation}
        for invalid in ({"value":"private"},{"source":"https://url.invalid/?key=private"},
                        {"source":"https://user:private@invalid.example/form"},
                        {"selector":"a\nb"},{"width":-1},{"width":True},{"style":"x"*630}):
            api(path+"/draft",{**draft,"citation":{**citation,"element":{**element,**invalid}}},expect=400)
        saved=api(path+"/draft",draft)
        assert saved["citation"]==citation
        assert not api(path+"/messages")["messages"]
        sent=api(path+"/messages",submit(pid,saved["version"]),expect=201)
        assert sent["text"].endswith("帮我看看按钮") and "pendingWork" not in sent
        assert all(value in sent["text"] for value in ("https://example.invalid/settings","button#save","140 × 42 px","(24, 88)","保存设置"))
        assert "citation" not in api(path+"/draft")
        run=_version(manager.project_tasks,pid)
        citation["runId"]=run
        element["source"]="已验版本 V1"
        revision=api(path+"/draft",{**draft,"version":api(path+"/draft")["version"],"discussion":False})
        with patch.object(manager.project_tasks.work,"schedule_message") as enqueue:
            sent=api(path+"/messages",submit(pid,revision["version"]),expect=201)
            enqueue.assert_called_once()
            assert sent["pendingWork"]["revisionOf"]==run


@pytest.mark.skipif(sys.platform!="win32" or not (ui_root()/"index.html").is_file(),
                    reason="requires the built workbench and a Windows browser")
def test_browser_pick_survives_server_restore_without_clicking_or_sending(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    with service(tmp_path) as (api, manager), pw.sync_playwright() as driver:
        pid,sid = project_session(tmp_path, api)
        run = _version(manager.project_tasks,pid)
        browser = _launch(driver)
        try:
            page = browser.new_page(locale="zh-CN")
            page.set_default_timeout(7000)
            page.goto(f"{api.base}/ui/?project={pid}&session={sid}&page=browser")
            composer = page.get_by_role("textbox",name="会话输入框")
            composer.fill("这个按钮往下挪一点")
            page.get_by_role("button",name="预览 V1",exact=True).click()
            frame = page.frame_locator('iframe[title="已验版本 V1"]')
            button = frame.locator("#confirm")
            button.wait_for()
            picker = page.get_by_role("button",name="选取元素",exact=True)
            picker.click()
            button.locator("span").hover()
            frame.locator("[data-forchat-inspector]").wait_for(state="attached")
            frame.locator("body").press("Escape")
            picker.wait_for()
            picker.click()
            button.locator('span').click()
            page.get_by_role("button",name="查看元素引用").wait_for()
            assert composer.input_value()=="这个按钮往下挪一点"
            assert button.inner_text()=="保存设置"
            draft=wait_for_draft(api,sid,"button#confirm")
            element=draft["citation"]["element"]
            assert (element["width"],element["height"]) == (156,44)
            assert "保存设置" in element["label"] and "V1" in element["source"]
            assert draft["citation"]["runId"]==run
            assert "not-a-real-pass" not in str(draft) and "textarea-private" not in str(draft)
            assert not api(f"/sessions/{sid}/messages")["messages"]
            assert not frame.locator("body").evaluate("()=>!!window.forchat")
            assert not frame.locator("body").evaluate("()=>{try{return !!parent.document}catch{return false}}")
            assert "保存设置" not in page.evaluate("()=>JSON.stringify([localStorage,sessionStorage])")
            picker.click()
            button.locator("span").hover()
            frame.locator("body").press("ArrowUp")
            frame.locator("body").press("Enter")
            group=wait_for_draft(api,sid,"section#settings")
            assert "textarea-private" not in str(group) and "not-a-real-pass" not in str(group)
            picker.click()
            button.locator("span").click()
            wait_for_draft(api,sid,"button#confirm")
            button.click()
            assert button.inner_text()=="已触发"
            page.reload()
            page.get_by_role("button",name="查看元素引用").click()
            page.get_by_role("dialog").get_by_text("button#confirm",exact=True).wait_for()
            page.keyboard.press("Escape")
            page.get_by_role("button",name="取消引用").click()
            assert composer.input_value()=="这个按钮往下挪一点"
        finally:
            browser.close()
