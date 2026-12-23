"""视觉工具自检：read_image / image_diff / page_text（无浏览器时跳过）。"""
from __future__ import annotations

import http.server
import json
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import registry, tools  # noqa: F401
from forchat.isolation import workspace_scope


def _make_image(path: Path, color: tuple[int, int, int], size=(120, 80)) -> None:
    from PIL import Image

    Image.new("RGB", size, color).save(path)


def test_read_image_marker() -> None:
    target = tmpdir() / "a.png"
    _make_image(target, (255, 0, 0))
    out = registry.execute("read_image", __import__("json").dumps({"path": str(target)}))
    assert out.startswith("@@IMAGE:") and "a.png" in out, out


def test_image_diff_identical_and_different() -> None:
    from PIL import Image

    work = tmpdir()
    ref, same, diff = work / "ref.png", work / "same.png", work / "diff.png"
    Image.new("RGB", (80, 60), (255, 255, 255)).save(ref)
    Image.new("RGB", (80, 60), (255, 255, 255)).save(same)
    Image.new("RGB", (80, 60), (255, 0, 0)).save(diff)

    import json

    with workspace_scope(work):
        out = registry.execute("image_diff", json.dumps({
            "reference": str(ref), "candidate": str(same),
        }))
        assert "差异像素 0.00%" in out, out

        out = registry.execute("image_diff", json.dumps({
            "reference": str(ref), "candidate": str(diff),
        }))
    assert "差异像素 100.00%" in out, out
    assert "@@IMAGE:" in out


def test_page_text_extracts_body() -> None:
    if sys.platform != "win32":
        return
    from forchat.tools.page_screenshot import _browser

    if not _browser():
        return

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server 约定
            body = "<html><body><h1>推荐</h1><nav>首页 视频</nav></body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    old = os.environ.get("FORCHAT_WEB_ALLOW_PRIVATE")
    os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
    try:
        url = f"http://127.0.0.1:{server.server_port}/"
        out = registry.execute("page_text", __import__("json").dumps({"url": url}))
    finally:
        server.shutdown()
        if old is None:
            os.environ.pop("FORCHAT_WEB_ALLOW_PRIVATE", None)
        else:
            os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = old
    assert "推荐" in out and "首页" in out, out


def test_image_palette_detects_global_color_change() -> None:
    from PIL import Image

    work = tmpdir()
    ref, same, changed = work / "p_ref.png", work / "p_same.png", work / "p_changed.png"
    Image.new("RGB", (100, 100), (240, 240, 240)).save(ref)
    Image.new("RGB", (100, 100), (240, 240, 240)).save(same)
    Image.new("RGB", (100, 100), (20, 30, 200)).save(changed)

    import json

    out = registry.execute("image_palette", json.dumps({
        "reference": str(ref), "candidate": str(same),
    }))
    assert "配色差异 0.0%" in out, out
    single = registry.execute("image_palette", json.dumps({"reference": str(ref), "candidate": str(ref)}))
    assert "单图主色" in single and "配色差异" not in single

    out = registry.execute("image_palette", json.dumps({
        "reference": str(ref), "candidate": str(changed),
    }))
    assert "配色差异" in out and "配色差异 0.0%" not in out, out


def test_page_outline_order() -> None:
    if sys.platform != "win32":
        return
    from forchat.tools.page_screenshot import _browser

    if not _browser():
        return

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = ("<html><body><header>站点</header><nav><a href='/outage'>导出</a></nav>"
                    "<main><h1>推荐</h1><section>列表</section></main>"
                    "<footer>底部</footer></body></html>").encode()
            self.send_response(503 if self.path == "/outage" else 200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old = os.environ.get("FORCHAT_WEB_ALLOW_PRIVATE")
    os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        out = registry.execute("page_outline", json.dumps({"url": base + "/"}))
        try:
            import playwright  # noqa: F401
        except ImportError:
            pass
        else:
            def navigation(path):
                result = registry.execute("page_outline", json.dumps({
                    "url": base + path, "include_navigation": True,
                }))
                assert not result.startswith("错误"), result
                return json.loads(result)

            home, outage = navigation("/"), navigation("/outage")
            assert home["status"] == 200 and home["url"] == base + "/", home
            assert home["navigation"] == [{"text": "导出", "url": base + "/outage"}], home
            assert "heading:h1" in home["outline"], home
            assert outage["status"] == 503 and outage["url"] == base + "/outage", outage
    finally:
        server.shutdown()
        if old is None:
            os.environ.pop("FORCHAT_WEB_ALLOW_PRIVATE", None)
        else:
            os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = old
    assert "landmark:nav" in out and "heading:h1" in out, out
    assert out.index("landmark:nav") < out.index("heading:h1"), out


def test_layout_diff_detects_box_and_color() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/cand":
                body = ("<html><body style='margin:0'>"
                        "<header style='height:90px;background:#eee'>H</header>"
                        "<main style='color:#222'>M</main></body></html>").encode()
            else:
                body = ("<html><body style='margin:0'>"
                        "<header style='height:50px;background:#ddd'>H</header>"
                        "<main style='color:#222'>M</main></body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old = os.environ.get("FORCHAT_WEB_ALLOW_PRIVATE")
    os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        with workspace_scope(tmpdir()):
            out = registry.execute("layout_diff", __import__("json").dumps({
                "reference": base + "/ref", "candidate": base + "/cand",
                "width": 800, "height": 600,
            }))
    finally:
        server.shutdown()
        if old is None:
            os.environ.pop("FORCHAT_WEB_ALLOW_PRIVATE", None)
        else:
            os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = old
    assert "布局对比" in out, out
    assert "几何差异" in out, out
    assert "样式差异" in out and "background" in out, out


def test_image_crop_keeps_detail() -> None:
    from PIL import Image

    work = tmpdir()
    source = work / "page.png"
    Image.new("RGB", (400, 300), (200, 200, 200)).save(source)
    import json

    with workspace_scope(work):
        out = registry.execute("image_crop", json.dumps({
            "path": str(source), "x": 10, "y": 20, "width": 120, "height": 80,
        }))
    assert "@@IMAGE:" in out, out
    match = out.split("@@IMAGE:", 1)[1].split("@@", 1)[0]
    crop = Image.open(match)
    assert crop.size == (120, 80)


def test_page_components_extracts_candidates() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return
    import http.server
    import json
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = ("<html><body><header>H</header><main>"
                    + "".join(f"<div class='video-card'>C{i}</div>" for i in range(4))
                    + "</main></body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old = os.environ.get("FORCHAT_WEB_ALLOW_PRIVATE")
    os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
    try:
        out = registry.execute(
            "page_components",
            json.dumps({"url": f"http://127.0.0.1:{server.server_port}/"}),
        )
    finally:
        server.shutdown()
        if old is None:
            os.environ.pop("FORCHAT_WEB_ALLOW_PRIVATE", None)
        else:
            os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = old
    data = json.loads(out)
    assert data["components"], data
    assert data["groups"], data


def test_image_validate_rejects_black_band() -> None:
    from PIL import Image

    work = tmpdir()
    bad = work / "bad.png"
    image = Image.new("RGB", (100, 50), (60, 120, 60))
    for y in range(30, 50):
        for x in range(100):
            image.putpixel((x, y), (0, 0, 0))
    image.save(bad)
    out = registry.execute("image_validate", json.dumps({
        "path": str(bad), "expected_width": 100, "expected_height": 50,
    }))
    assert "不合格" in out and "黑边" in out, out


def main() -> int:
    return run("视觉工具自检", [
        ("read_image 标记", test_read_image_marker),
        ("image_diff 相同/不同", test_image_diff_identical_and_different),
        ("image_palette 全局配色", test_image_palette_detects_global_color_change),
        ("page_text 提取正文", test_page_text_extracts_body),
        ("page_outline 结构顺序", test_page_outline_order),
        ("layout_diff 布局/样式", test_layout_diff_detects_box_and_color),
        ("image_crop 局部放大", test_image_crop_keeps_detail),
        ("page_components 候选", test_page_components_extracts_candidates),
        ("image_validate 黑边", test_image_validate_rejects_black_band),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
