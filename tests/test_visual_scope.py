"""Visual checks must measure comparable inputs and the specified region."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from forchat.isolation import workspace_scope
from forchat.policy import Policy
from forchat.tools.image_diff import image_diff
from forchat.tools.page_layout import compare_layouts, page_layout
from forchat.tools.page_screenshot import page_screenshot


def test_exact_image_diff_rejects_an_unlike_viewport(tmp_path):
    from PIL import Image

    Image.new("RGB", (80, 60), "white").save(tmp_path / "ref.png")
    Image.new("RGB", (120, 90), "white").save(tmp_path / "impl.png")
    with workspace_scope(tmp_path):
        failure = image_diff("ref.png", "impl.png")
        assert failure.startswith("错误：") and "尺寸" in failure and "@@IMAGE:" not in failure
        resized = image_diff("ref.png", "impl.png", resize_candidate=True)
    assert "缩放" in resized and "0.00%" in resized


def test_page_screenshot_named_output_requires_write_scope(tmp_path):
    policy = Policy(tmp_path)
    assert policy.check("page_screenshot", json.dumps({"url": "https://example.com"}), ["refs"]) is None
    allowed = {"url": "https://example.com", "output": "refs/home.png"}
    assert policy.check("page_screenshot", json.dumps(allowed), ["refs"]) is None
    outside = {**allowed, "output": "other/home.png"}
    denial = policy.check("page_screenshot", json.dumps(outside), ["refs"])
    assert denial and "授权范围" in denial


def test_named_screenshot_writes_only_a_successful_document(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    from PIL import Image

    from examples.fixture_navigation import local_site

    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    output = "refs/home.png"
    target = tmp_path / output
    with local_site(0) as (urls, _), workspace_scope(tmp_path):
        result = page_screenshot(urls[0], 640, 360, output=output)
        if "Executable doesn't exist" in result:
            pytest.skip("Chromium or Edge is required for the named capture check")
        assert "HTTP 200" in result and f"@@IMAGE:{target}@@" in result, result
        with Image.open(target) as frame:
            assert frame.size == (640, 360)
        original = target.read_bytes()
        failure = page_screenshot(urls[-1], 640, 360, output=output)
        assert failure.startswith("错误：") and "503" in failure and target.read_bytes() == original, failure
        failure = page_screenshot(urls[0] + "redirect", 640, 360, output="refs/redirect.png")
        assert failure.startswith("错误：") and "跳转" in failure, failure
        assert not (tmp_path / "refs/redirect.png").exists()


def test_unnamed_screenshot_fallback_writes_only_a_successful_document(tmp_path, monkeypatch):
    from importlib import import_module
    from types import SimpleNamespace

    pytest.importorskip("playwright.sync_api")
    from PIL import Image

    from examples.fixture_navigation import local_site

    module = import_module("forchat.tools.page_screenshot")
    monkeypatch.setattr(module, "_browser", lambda: "headless")
    monkeypatch.setattr(module.exec_mod, "run_simple",
                        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    with local_site(0) as (urls, _), workspace_scope(tmp_path):
        result = page_screenshot(urls[0], 640, 360)
        if "Executable doesn't exist" in result:
            pytest.skip("Chromium or Edge is required for the fallback capture check")
        assert "HTTP 200" in result and "@@IMAGE:" in result, result
        target, = (tmp_path / ".screenshots").glob("*.png")
        assert f"@@IMAGE:{target}@@" in result
        with Image.open(target) as frame:
            assert frame.size == (640, 360)

        failure = page_screenshot(urls[-1], 640, 360)
        assert failure.startswith("错误：") and "HTTP 503" in failure and "@@IMAGE:" not in failure, failure
        redirected = page_screenshot(urls[0] + "redirect", 640, 360)
        assert redirected.startswith("错误：") and "跳转" in redirected and "@@IMAGE:" not in redirected, redirected
        assert list((tmp_path / ".screenshots").glob("*.png")) == [target]


def test_layout_can_measure_used_fonts_separately_from_css_fallbacks(monkeypatch):
    pytest.importorskip("playwright.sync_api")
    from examples.fixture_navigation import serve_routes

    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    markup = ('<!doctype html><meta charset="utf-8"><html lang="zh-CN"><style>'
              'h1 {font-family: MissingFixtureFont123, Arial, sans-serif}'
              '</style><h1 id="subject">MAP 城市</h1><span>WWW</span><span>iii</span>')
    with serve_routes(0, {"/": (200, {"Content-Type": "text/html"}, markup.encode())}) as (base, _):
        assert page_layout(base, include_fonts=True).startswith("错误：")
        data = page_layout(base, selector="#subject", include_fonts=True)
        if "Executable doesn't exist" in data:
            pytest.skip("Chromium or Edge is required for the rendered font check")
        measured = json.loads(data)["nodes"][0]
        assert measured["style"]["fontFamily"] == "MissingFixtureFont123"
        assert "Arial" in measured["style"]["fontFamilyStack"]
        fonts = measured["platformFonts"]["fonts"]
        assert all(font["familyName"] and font["familyName"] != "MissingFixtureFont123" for font in fonts)
        assert sum(font["glyphCount"] for font in fonts) >= 5
        assert "唯一" in page_layout(base, selector="span", include_fonts=True)


def test_layout_measures_one_exact_selector_despite_unrelated_nodes(monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_WEB_ALLOW_PRIVATE", "1")
    fixture = Path(__file__).resolve().parents[1] / "examples/visual-pair/pages"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = {"/reference": "reference.html", "/candidate": "candidate.html",
                     "/duplicate": "duplicate.html"}.get(self.path)
            if route is None:
                self.send_error(404)
                return
            content = (fixture / route).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            try:
                result = compare_layouts(base + "/reference", base + "/candidate", 320, 240, selector="#status")
            except playwright.Error as error:
                if "Executable doesn't exist" not in str(error):
                    raise
                pytest.skip("Chromium or Edge is required for the rendered layout check")
            assert result["selector"] == "#status"
            assert len(result["box_diffs"]) == 1
            assert result["box_diffs"][0]["delta_xywh"] == [0, 12, 0, 0], json.dumps(result)
            with pytest.raises(RuntimeError, match="唯一"):
                compare_layouts(base + "/reference", base + "/duplicate", 320, 240, selector=".status")
        finally:
            server.shutdown()
            thread.join(timeout=3)
