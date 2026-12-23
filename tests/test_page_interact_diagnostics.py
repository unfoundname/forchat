"""Exercise navigation and renderer failures through the public acceptance tool."""
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from forchat.isolation import workspace_scope
from forchat.tools.page_interact import page_interact


def test_missing_preview_identifies_the_required_handoff_without_opening_a_browser(tmp_path):
    pytest.importorskip("playwright.sync_api")
    with workspace_scope(tmp_path):
        result = page_interact(path="dist/demo.html", output=".screenshots/preview.png")
    assert result.startswith("错误") and "dist/demo.html" in result
    assert "delivery_commands" in result and "outputs" in result
    assert "WinError" not in result and not list(tmp_path.rglob("*.png"))


def test_local_scripted_interaction_and_named_evidence_stay_in_slice(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from forchat.isolation import visual_worktree_scope
    from forchat.policy import Policy
    from forchat.workflows.dispatch_paths import worker_tool_paths

    checkout = ".worktrees/child"
    tree = tmp_path / checkout
    tree.mkdir(parents=True)
    (tree / "index.html").write_text(
        '<button>Show total</button><output hidden>Total 7</output><script src="main.js"></script>', encoding="utf-8")
    (tree / "main.js").write_text("document.querySelector('button').onclick=()=>{"
                                  "const node=document.querySelector('output');node.hidden=!node.hidden}", encoding="utf-8")
    args = worker_tool_paths({"slice_checkout": checkout}, "page_interact", {
        "path": "index.html", "actions": [{"type": "click", "selector": "button", "wait_ms": 0}],
        "output": ".screenshots/shown.png", "settle_ms": 0,
    })
    assert args["path"] == checkout + "/index.html"
    assert Policy(tmp_path).check("page_interact", json.dumps({**args, "output":"other/s.png"}), [checkout])
    with workspace_scope(tmp_path), visual_worktree_scope(checkout):
        result = page_interact(**args)
        assert "@@IMAGE:" in result, result
        observed = json.loads(result.splitlines()[0])
        assert "Total 7" in observed["text"] and observed["page_error_count"] == 0
        assert (tree / ".screenshots/shown.png").is_file()
        assert not (tmp_path / ".screenshots").exists()
        assert page_interact(**{**args,"output":"index.html"}).startswith("错误")
        assert page_interact(**{**args,"url":"https://example.com"}).startswith("错误")


def test_interaction_distinguishes_navigation_and_page_errors(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    (tmp_path / "index.html").write_text(
        '<button onclick="throw Error(\'handler failed\')">Send</button>'
        '<script>throw Error("boot failed")</script>', encoding="utf-8",
    )
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            actions = [{"type": "click", "selector": "button"}]
            with workspace_scope(tmp_path):
                missing = page_interact(url + "missing", actions)
                initial = json.loads(page_interact(url))
                result = json.loads(page_interact(url, actions))
        finally:
            server.shutdown()
    assert "HTTP 404" in missing
    assert initial["text"] == "Send" and initial["page_error_count"] == 1
    assert initial["screenshot"] != result["screenshot"]
    assert {str(p) for p in (tmp_path/".screenshots").glob("*.png")} == {initial["screenshot"],result["screenshot"]}
    assert [(e["stage"], e["message"]) for e in result["page_errors"]] == [
        ("navigation", "boot failed"), ("actions[0]", "handler failed"),
    ]


def test_form_input_and_focused_keyboard_actions(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    (tmp_path / "index.html").write_text("""
        <input id=name><input type=password id=pwd><p id=result></p>
        <script>
        document.addEventListener('keydown', e => {
          if (e.key === 'Escape') document.querySelector('#result').textContent +=
            document.querySelector('#name').value + ' escaped.';
          if (e.key === 'Enter') throw Error(document.querySelector('#pwd').value);
        });
        </script>""", encoding="utf-8")
    secret = "temporary-test-password"
    actions = [
        {"type": "fill", "selector": "#name", "value": "One"},
        {"type": "type", "selector": "#name", "text": "Two"},
        {"type": "press", "key": "Escape"},
        {"type": "keyboard", "key": "Escape"},
        {"type": "fill", "selector": "#pwd", "value": secret},
        {"type": "press", "selector": "#pwd", "key": "Enter"},
    ]
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with workspace_scope(tmp_path):
                receipt = page_interact(f"http://127.0.0.1:{server.server_port}/", actions)
        finally:
            server.shutdown()
    assert secret not in receipt
    result = json.loads(receipt)
    assert result["text"] == "OneTwo escaped.OneTwo escaped."
    assert result["page_error_count"] == 1


def test_invalid_form_action_is_rejected_before_navigation(monkeypatch):
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    result = page_interact("http://127.0.0.1:1/", [
        {"type": "click", "selector": "#open"}, {"type": "fill", "selector": "#name"},
    ])
    assert "actions[1]" in result and "value" in result


def test_long_interaction_and_a_unique_field_inside_a_form_group(tmp_path):
    pytest.importorskip("playwright.sync_api")
    (tmp_path / "index.html").write_text("""
        <section id="query"><span>Search</span><input oninput="out.textContent=this.value"></section>
        <button id="step" onclick="this.textContent=Number(this.textContent)+1">0</button>
        <output id="out"></output>
    """, encoding="utf-8")
    actions = [{"type": "fill", "selector": "#query", "value": "sample", "wait_ms": 0}]
    actions.extend({"type": "click", "selector": "#step", "wait_ms": 0} for _ in range(31))
    with workspace_scope(tmp_path):
        result = page_interact(path="index.html", actions=actions, width=700, height=440, settle_ms=0,
                               checkpoints={".screenshots/first.png": 0, ".screenshots/last.png": 32})
    assert result.startswith("{"), result
    info = json.loads(result.splitlines()[0])
    assert [s["after"] for s in info["checkpoints"]] == [0, 32]
    assert "31" in info["text"] and "sample" in info["text"] and not info["page_errors"]


def test_ambiguous_target_has_actionable_safe_diagnostic_and_no_fake_picture(tmp_path):
    pytest.importorskip("playwright.sync_api")
    (tmp_path / "index.html").write_text(
        '<meta charset="UTF-8"><div id="box"><input data-testid="search-term"><input id="key" type="password" value="private-value"></div>'
        '<div role="dialog"><textarea aria-label="修改公告">internal draft</textarea></div>'
        '<textarea placeholder="输入消息…">message draft</textarea>',encoding="utf8")
    with workspace_scope(tmp_path):
        result = page_interact(path="index.html", actions=[{"type": "fill", "selector": "#box", "value": "abc"}],
                               settle_ms=0, output=".screenshots/invalid.png")
        bad = page_interact(path="index.html", checkpoints={".screenshots/initial.png": 1}, actions=[])
        duplicate = page_interact(path="index.html", actions=[{"type":"click","selector":"input"}],settle_ms=0)
    assert "actions[0]" in result and "search-term" in result and "2" in result
    assert "private-value" not in result and "abc" not in result
    assert "nth=" in duplicate and "private-value" not in duplicate
    assert 'textarea[aria-label="修改公告"]' in duplicate
    assert 'textarea[placeholder="输入消息…"]' in duplicate
    assert 'draft' not in duplicate
    assert "actions 为空" in bad and "0" in bad
    assert not list(tmp_path.rglob("*.png"))


def test_browser_returns_specific_locators_without_guessing_or_reading_form_values(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr("forchat.tools.page_interact._ACTION_TIMEOUT", 300)
    (tmp_path / "index.html").write_text(
        '<meta charset="UTF-8"><div id="sidebar"><button class="room">Office</button></div>'
        '<button title="Pinned rooms">Office</button>'
        '<div role="dialog"><textarea placeholder="输入公告">confidential draft</textarea></div>'
        '<input type="password" id="secret" value="confidential">',
        encoding="utf8",
    )
    with workspace_scope(tmp_path):
        ambiguous = page_interact(path="index.html", settle_ms=0, actions=[
            {"type": "click", "selector": 'button:has-text("Office")'}])
        missing = page_interact(path="index.html", settle_ms=0, actions=[
            {"type": "fill", "selector": 'textarea[aria-label="公告"]', "value": "new draft"}])
    assert 'button.room' in ambiguous and 'button[title="Pinned rooms"]' in ambiguous
    assert 'textarea[placeholder="输入公告"]' in missing and "actions[0]" in missing
    assert "secret" not in ambiguous + missing and "draft" not in ambiguous + missing
    assert "confidential" not in ambiguous + missing
    assert not list(tmp_path.rglob("*.png"))


def test_reduced_motion_reports_actual_styles_and_page_preference(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    (tmp_path / "index.html").write_text("""
        <style>#card {animation: pulse 2s infinite} @keyframes pulse {to {opacity:.5}}
        @media(prefers-reduced-motion: reduce){#card {animation:none}}</style>
        <div id="card">Loading</div>""", encoding="utf-8")
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            with workspace_scope(tmp_path):
                for preference, expected in (("reduce", "none"), ("no-preference", "pulse")):
                    result = json.loads(page_interact(url, [], ["#card", "#absent"], reduced_motion=preference))
                    receipt = result["reduced_motion"]
                    assert receipt["matches_reduce"] == (preference == "reduce")
                    assert receipt["styles"]["#card"]["animationName"] == expected
                    assert "#absent" not in receipt["styles"] and result["counts"]["#absent"] == 0
        finally:
            server.shutdown()

def test_loading_observation_can_skip_the_settling_delay(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    (tmp_path / "index.html").write_text("""
        <span id="loading">Loading</span><script>
        addEventListener('DOMContentLoaded', () => setTimeout(() => {
          document.querySelector('#loading').id = 'ready'
        }, 1500));</script>""", encoding="utf-8")
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            with workspace_scope(tmp_path):
                for delay, counts in ((0, {"#loading": 1, "#ready": 0}), (1800, {"#loading": 0, "#ready": 1})):
                    assert json.loads(page_interact(url, [], list(counts), settle_ms=delay))["counts"] == counts
        finally:
            server.shutdown()
