"""Exercise Chrome CLI receipts without launching the desktop or a network listener."""
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat.isolation import workspace_scope
from forchat.tools import _candidate_browser


def test_static_preview_uses_local_html_and_css_without_running_scripts(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from PIL import Image
    from playwright.sync_api import Error, sync_playwright

    from forchat.tools.page_layout import _launch

    with sync_playwright() as pw:
        try:
            _launch(pw).close()
        except Error as exc:
            pytest.skip(f"No local Chromium: {exc}")
    folder = tmp_path / "design"
    folder.mkdir()
    (folder / "tokens.css").write_text("body { margin: 0; background: #19a060; }", encoding="utf-8")
    (folder / "preview.html").write_text(
        '<link rel="stylesheet" href="tokens.css"><body>Design fixture'
        '<script>document.body.textContent = "script ran"</script></body>', encoding="utf-8",
    )
    screenshot = import_module("forchat.tools.page_screenshot").page_screenshot
    page_text = import_module("forchat.tools.page_text").page_text
    with workspace_scope(tmp_path):
        assert page_text(path="design/preview.html") == "Design fixture"
        result = screenshot(path="design/preview.html", output="preview.png", width=100, height=80)
        assert "网页已截取" in result, result
        assert "read_image" in screenshot(url="file:///design/reference.png")
        assert page_text(path="../preview.html").startswith("错误：")
    with Image.open(tmp_path / "preview.png") as image:
        assert image.convert("RGB").getpixel((90, 70)) == (25, 160, 96)


@pytest.mark.parametrize("name", ["page_screenshot", "page_text", "page_outline"])
def test_failed_navigation_cannot_be_a_successful_capture(tmp_path, monkeypatch, name):
    module = import_module(f"forchat.tools.{name}")
    monkeypatch.setattr(module, "_browser", lambda: "headless")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    proc = SimpleNamespace(
        returncode=0, stdout="<html><body>Browser error document</body></html>",
        stderr="Page load failed: net::ERR_CONNECTION_REFUSED\n" + "renderer noise " * 80,
    )
    monkeypatch.setattr(module.exec_mod, "run_simple", lambda *args, **kwargs: proc)

    def refuse_fallback(*_args, **_kwargs):
        pytest.fail("known CLI navigation error must not be retried")

    monkeypatch.setattr(_candidate_browser, "document", refuse_fallback)
    if name == "page_screenshot":
        monkeypatch.setattr(module, "_capture_named", refuse_fallback)
    with workspace_scope(tmp_path):
        receipt = getattr(module, name)("http://127.0.0.1:5273/")
    assert receipt.startswith("错误：") and "net::ERR_CONNECTION_REFUSED" in receipt
    assert "renderer noise" not in receipt and "@@IMAGE:" not in receipt


@pytest.mark.parametrize(("returncode", "original", "fallback"), [
    (0, None, True), (0, b"", True), (1, None, False), (0, b"\x89PNG\r\n\x1a\nCLI image", False),
])
def test_unnamed_screenshot_only_retries_a_successful_cli_without_png(tmp_path, monkeypatch, returncode, original, fallback):
    module = import_module("forchat.tools.page_screenshot")
    monkeypatch.setattr(module, "_browser", lambda: "headless")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    paths = []
    retried = []
    url = "http://127.0.0.1:5273/"

    def cli(command, **_kwargs):
        path = Path(next(flag.removeprefix("--screenshot=") for flag in command if flag.startswith("--screenshot=")))
        paths.append(path)
        if original is not None:
            path.write_bytes(original)
        return SimpleNamespace(returncode=returncode, stdout="", stderr="")

    def checked_capture(requested, width, height, hide_scrollbars, output):
        assert (requested, width, height, hide_scrollbars) == (url, 320, 240, False)
        assert Path(output) == paths[0]
        retried.append(output)
        return f"网页已截取（HTTP 200） @@IMAGE:{output}@@"

    monkeypatch.setattr(module.exec_mod, "run_simple", cli)
    monkeypatch.setattr(module, "_capture_named", checked_capture)
    with workspace_scope(tmp_path):
        receipt = module.page_screenshot(url, 100, 100, hide_scrollbars=False)
    assert bool(retried) is fallback
    if returncode:
        assert "rc=1" in receipt and "@@IMAGE:" not in receipt
    else:
        assert f"@@IMAGE:{paths[0]}@@" in receipt


@pytest.mark.parametrize(("name", "expected"), [("page_text", "Visible fixture"), ("page_outline", "heading:h1")])
def test_empty_cli_dump_reuses_browser_with_main_document_guards(monkeypatch, name, expected):
    module = import_module(f"forchat.tools.{name}")
    monkeypatch.setattr(module, "_browser", lambda: "headless")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    proc = SimpleNamespace(returncode=0, stdout=" ", stderr="")
    monkeypatch.setattr(module.exec_mod, "run_simple", lambda *args, **kwargs: proc)
    calls = []
    url = "http://127.0.0.1:5273/"

    def document(requested):
        assert _candidate_browser.strict.get()
        assert requested == url
        calls.append(requested)
        return "<html><body><h1>Visible fixture</h1></body></html>"

    monkeypatch.setattr(_candidate_browser, "document", document)
    receipt = getattr(module, name)(url)
    assert not receipt.startswith("错误：") and expected in receipt, receipt
    assert calls == [url] and not _candidate_browser.strict.get()


@pytest.mark.parametrize("name", ["page_text", "page_outline"])
def test_empty_cli_dump_surfaces_playwright_http_failure(monkeypatch, name):
    module = import_module(f"forchat.tools.{name}")
    monkeypatch.setattr(module, "_browser", lambda: "headless")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    proc = SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(module.exec_mod, "run_simple", lambda *args, **kwargs: proc)

    def document(_url):
        assert _candidate_browser.strict.get()
        raise ValueError("HTTP 503")

    monkeypatch.setattr(_candidate_browser, "document", document)
    receipt = getattr(module, name)("http://127.0.0.1:5273/")
    assert receipt.startswith("错误：") and "HTTP 503" in receipt


def test_page_text_distinguishes_body_from_code_and_absent_dom(monkeypatch):
    module = import_module("forchat.tools.page_text")
    monkeypatch.setattr(module, "_browser", lambda: "headless")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    proc = SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(module.exec_mod, "run_simple", lambda *args, **kwargs: proc)
    monkeypatch.setattr(_candidate_browser, "document", lambda _url: "")
    url = "http://127.0.0.1:5273/"
    assert "没有返回 DOM" in module.page_text(url)
    proc.stdout = "<html><head><title>Title</title></head><body><script>if (a < b) fail()</script><style>.hidden{}</style></body></html>"
    assert "没有可提取的正文" in module.page_text(url)
    proc.stdout = proc.stdout.replace("</body>", "<h1>消息</h1><p>A &amp; B</p></body>")
    assert module.page_text(url) == "消息 A & B"
