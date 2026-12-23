"""Notes persisted as portable Markdown and exposed to local clients."""
from __future__ import annotations

import base64
import io
import json
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PIL import Image
from test_server import _manager

from forchat import note_library
from forchat.note_library import (
    LIBRARY_DIR,
    LibraryUnavailable,
    NoteChanged,
    NoteLibrary,
    recent_notes,
)
from forchat.providers import FakeProvider
from forchat.server import _make_handler

QUOTE = "  保留原句\r\n\r\n### Markdown 和空行\r\n最后一行  \n\n"
SOURCE = "https://example.org/story?q=note#excerpt"
CAPTURE = {"text": QUOTE, "sourceTitle": "网页标题", "sourceUrl": SOURCE,
           "capturedAt": "2026-11-25T14:20:30.000Z", "dedupeKey": "b" * 64}
ROUTE = "/plugins/notes"


def png_capture() -> tuple[dict, bytes]:
    buffer = io.BytesIO()
    Image.effect_noise((650, 650), 65).save(buffer, format="PNG")
    image = buffer.getvalue()
    payload = {key: value for key, value in CAPTURE.items() if key != "text"}
    return {**payload, "image": {"dataUrl": "data:image/png;base64," + base64.b64encode(image).decode()}}, image


def test_image_capture_publishes_portable_verified_asset(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    settings = tmp_path / "settings.json"
    library = NoteLibrary(settings)
    library.set_root(str(root))
    payload, content = png_capture()
    note, duplicate = library.create(payload, browser=True)
    assert not duplicate and note["text"] == ""
    assert note["image"]["url"] == f"{ROUTE}/items/{note['id']}/image"
    path = Path(note["path"])
    asset = path.parent / f"{note['id']}.png"
    assert asset.read_bytes() == content
    assert f"![图片摘录]({asset.name})" in path.read_text(encoding="utf-8")
    assert NoteLibrary(settings).image(note["id"]) == ("image/png", content)
    assert library.create(payload, browser=True) == (note, True)
    asset.unlink()
    assert library.create(payload, browser=True) == (note, True)
    assert asset.read_bytes() == content
    asset.write_bytes(b"changed")
    with pytest.raises(NoteChanged):
        library.image(note["id"])
    with pytest.raises(NoteChanged):
        library.create(payload, browser=True)
    assert asset.read_bytes() == b"changed"
    with pytest.raises(ValueError, match="图片内容"):
        library.create({**payload, "image": {"dataUrl": payload["image"]["dataUrl"].replace("image/png", "image/gif")}},
                       browser=True)


def test_library_preserves_exact_quotes_and_groups_file_collections(tmp_path, monkeypatch):
    config = tmp_path / "state" / "library.json"
    root = tmp_path / "私人笔记"
    root.mkdir()
    unrelated = root / "existing.md"
    unrelated.write_text("leave it alone", encoding="utf-8")
    library = NoteLibrary(config)
    assert library.list() == {"root": None, "items": [], "hasMore": False}
    with pytest.raises(LibraryUnavailable):
        library.create(CAPTURE, browser=True)
    assert library.set_root(str(root))["root"] == str(root)
    clip, duplicate = library.create(CAPTURE, browser=True)
    assert not duplicate
    assert library.create(CAPTURE, browser=True) == (clip, True)
    assert Path(clip["path"]).parent == root / LIBRARY_DIR / "摘录"
    capture_time = note_library._capture_time
    timestamps = iter(("2026-11-25T14:20:31.000Z", "2026-11-25T14:20:32.000Z"))
    with monkeypatch.context() as clock:
        clock.setattr(note_library, "_capture_time", lambda _value: capture_time(next(timestamps)))
        journal, _ = library.create({"kind": "journal", "title": "今天", "text": "  内容\n"})
        prompt, _ = library.create({"kind": "prompt", "title": "Straße", "text": "常用提示"})
    assert Path(journal["path"]).parent == root / LIBRARY_DIR / "日记"
    assert Path(prompt["path"]).parent == root / LIBRARY_DIR / "提示词"

    reopened = NoteLibrary(config)
    assert reopened.get(clip["id"]) == clip
    assert reopened.list(limit=1)["hasMore"]
    assert reopened.list(limit=1, offset=1)["items"][0]["id"] == journal["id"]
    assert reopened.list(query="STRASSE", kind="prompt")["items"] == [prompt]
    assert reopened.list(query="最后一行", kind="clip")["items"] == [clip]
    assert reopened.list(query="example.org")["items"] == [clip]
    assert all("path" not in item for item in recent_notes(state_path=config))
    assert unrelated.read_text(encoding="utf-8") == "leave it alone"

    commented = reopened.save_comment(clip, "简评仍保留引用。")
    raw = Path(clip["path"]).read_bytes().decode("utf-8")
    assert QUOTE in raw and "## AI 简评" in raw and SOURCE in raw
    assert commented["text"] == QUOTE and reopened.get(clip["id"]) == commented


def test_library_rejects_symlinked_folders_and_ignores_unmanaged_files(tmp_path):
    library = NoteLibrary(tmp_path / "state.json")
    root = tmp_path / "library"
    outside = tmp_path / "other"
    root.mkdir()
    outside.mkdir()
    library.set_root(str(root))
    clips = root / LIBRARY_DIR / "摘录"
    fake = clips / ("20261125T142030000000Z-" + "a" * 32 + ".md")
    fake.write_text("# 外部文件", encoding="utf-8")
    assert library.list()["items"] == []
    fake.unlink()
    clips.rmdir()
    try:
        clips.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("本机未授权创建测试符号链接")
    with pytest.raises((LibraryUnavailable, OSError)):
        library.create(CAPTURE, browser=True)
    assert list(outside.iterdir()) == []


def test_library_ignores_hardlinked_files(tmp_path):
    library = NoteLibrary(tmp_path / "settings.json")
    root = tmp_path / "notes"
    root.mkdir()
    library.set_root(str(root))
    clip, _ = library.create(CAPTURE, browser=True)
    os.link(clip["path"], tmp_path / "alias.md")
    assert library.list()["items"] == []
    with pytest.raises(LookupError):
        library.get(clip["id"])


def test_local_notes_http_gates_browser_writes_and_ai_access(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_PLUGIN_TOKEN", "scoped-browser-token")
    monkeypatch.setenv("FORCHAT_NOTES_CONFIG", str(tmp_path / "private" / "library.json"))
    manager = _manager(tmp_path)
    def model(messages):
        content = messages[-1]["content"]
        if isinstance(content, str) and "模型异常" in content:
            raise RuntimeError("internal provider details")
        return [
            {"choices": [{"delta": {"content": "一段"}}]},
            {"choices": [{"delta": {"content": "简评。"}, "finish_reason": "stop"}]},
        ]

    provider = FakeProvider(model)
    manager.provider_factory = lambda: provider
    folder = tmp_path / "笔记"
    folder.mkdir()
    handler = _make_handler(manager)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    extension = {"Origin": "chrome-extension://abcdefghijklmnop",
                 "X-ForChat-Token": "scoped-browser-token"}

    def call(path, body=None, *, post=False, **headers):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        with urlopen(Request(base + ROUTE + path, data=data, headers={
            "Content-Type": "application/json", **headers,
        }, method="POST" if data is not None or post else "GET"), timeout=5) as response:
            return response.status, json.load(response)

    def denies(status, path, body=None, **headers):
        with pytest.raises(HTTPError) as failure:
            call(path, body, **headers)
        with failure.value as response:
            assert response.code == status
            assert json.load(response)["error"]

    try:
        denies(403, "/root", post=True, Origin="https://host.invalid")
        denies(403, "/root", post=True, **extension)
        denies(401, "/capture", post=True, Origin=extension["Origin"])
        denies(409, "/capture", CAPTURE, **extension)
        assert call("/root", {"path": str(folder)})[1]["root"] == str(folder)
        assert call("/capture", CAPTURE, **extension)[0] == 201
        _, receipt = call("/capture", CAPTURE, **extension)
        assert receipt["duplicate"] and set(receipt["item"]) == {"id", "kind", "title"}
        item_id = receipt["item"]["id"]
        denies(403, "/library", **extension)
        denies(403, f"/items/{item_id}/comment", post=True, **extension)
        denies(400, "/items", {"kind": "clip", "text": "example", "sourceUrl": "javascript:alert(1)"})
        assert provider.calls == 0
        assert call("/library?kind=clip&q=%E6%9C%80%E5%90%8E")[1]["items"][0]["text"] == QUOTE
        _, result = call(f"/items/{item_id}/comment", {})
        assert result["item"]["comment"] == "一段简评。"
        assert call(f"/items/{item_id}/comment", {})[1] == result
        assert provider.calls == 1
        context = json.loads(provider.seen[0][1]["content"])
        assert context == {"kind": "clip", "title": "网页标题", "text": QUOTE, "sourceTitle": "网页标题"}
        assert recent_notes()[0]["comment"] == "一段简评。"
        _, failure_case = call("/items", {"kind": "journal", "text": "模型异常"})
        denies(502, f"/items/{failure_case['item']['id']}/comment", {})
        assert call("/library?kind=journal")[1]["items"] == [failure_case["item"]]
        payload, png = png_capture()
        assert len(png) > 256_000
        status, receipt = call("/capture", payload, **extension)
        assert status == 201 and set(receipt["item"]) == {"id", "kind", "title"}
        image_id = receipt["item"]["id"]
        item = next(item for item in call("/library?kind=clip")[1]["items"] if item["id"] == image_id)
        deny_path = item["image"]["url"][len(ROUTE):]
        denies(403, deny_path, **extension)
        denies(403, deny_path, **{"Sec-Fetch-Site": "cross-site"})
        with urlopen(base + item["image"]["url"], timeout=5) as response:
            assert response.headers.get_content_type() == "image/png"
            assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
            assert response.read() == png

        comment_path = f"/items/{image_id}/comment"
        monkeypatch.setenv("FORCHAT_VISION", "0")
        denies(502, comment_path, {})
        assert provider.calls == 2
        monkeypatch.setenv("FORCHAT_VISION", "1")
        assert call(comment_path, {})[1]["item"]["comment"] == "一段简评。"
        assert provider.seen[-1][-1]["content"][1] == {
            "type": "image_url", "image_url": {"url": payload["image"]["dataUrl"]},
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        handler.stop_triggers()
