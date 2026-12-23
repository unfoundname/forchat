"""工具消息顺序：同一轮多个 tool call 时，图片必须排在所有 tool 消息之后。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def test_image_tools_roundtrip_in_bound_workspace():
    """References and generated images stay usable when host cwd differs."""
    import re

    from PIL import Image

    from forchat import registry, tools  # noqa: F401
    from forchat.isolation import workspace_scope
    from forchat.policy import Policy

    work = tmpdir()
    Image.new("RGB", (40, 20), "red").save(work / "ref.png")
    Image.new("RGB", (40, 20), "blue").save(work / "impl.png")
    with workspace_scope(work):
        for name, args, expected in [
            ("read_image", {"path": "ref.png"}, "@@IMAGE:"),
            ("image_validate", {"path": "ref.png"}, "素材合格"),
            ("image_palette", {"reference": "ref.png", "candidate": "impl.png"}, "配色差异"),
            ("image_diff", {"reference": "ref.png", "candidate": "impl.png"}, "差异像素"),
            ("image_crop", {"path": "ref.png", "x": 0, "y": 0, "width": 20, "height": 10}, "裁剪"),
        ]:
            output = registry.execute(name, json.dumps(args))
            assert expected in output, (name, output)
            for path in re.findall(r"@@IMAGE:(.+?)@@", output):
                assert Path(path).is_relative_to(work.resolve()), output
                assert Policy(work).check("read_image", json.dumps({"path": path})) is None
                assert "@@IMAGE:" in registry.execute("read_image", json.dumps({"path": path}))


def test_default_worker_crop_preserves_the_committed_installer_candidate(tmp_path):
    from hashlib import sha256

    import pytest
    from PIL import Image

    from forchat import registry, tools  # noqa: F401
    from forchat.heavy_installed_release import _committed_candidate
    from forchat.isolation import workspace_scope
    from forchat.worktree import initialize_snapshot_repository

    source = tmp_path.resolve()
    Image.new("RGB", (16, 12), "red").save(source / "reference.png")
    initialize_snapshot_repository(source)
    revision = _committed_candidate(source)
    args = {"path": "reference.png", "x": 1, "y": 2, "width": 8, "height": 6}
    with workspace_scope(source):
        first = registry.execute("image_crop", json.dumps({**args, "name": "named-detail.png"}))
        second = registry.execute("image_crop", json.dumps(args))
        assert first == second and "@@IMAGE:" in first
        target = Path(first.split("@@IMAGE:", 1)[1].removesuffix("@@"))
        assert registry.execute("read_image", json.dumps({"path": str(target)})) == f"@@IMAGE:{target}@@"

        digest = sha256(target.read_bytes()).hexdigest()
        assert target == source / ".forchat-sandbox-tmp" / "receipt-images" / f"{digest}.png"
        assert not (source / ".screenshots").exists()
        assert _committed_candidate(source) == revision

        explicit = registry.execute("image_crop", json.dumps({**args, "output": "detail/crop.png"}))
        assert f"@@IMAGE:{source / 'detail/crop.png'}@@" in explicit
        assert (source / "detail/crop.png").read_bytes() == target.read_bytes()
        with pytest.raises(ValueError, match="已提交"):
            _committed_candidate(source)


def test_standalone_crop_keeps_named_output(tmp_path, monkeypatch):
    from PIL import Image

    from forchat import registry, tools  # noqa: F401

    monkeypatch.chdir(tmp_path)
    Image.new("RGB", (16, 12), "blue").save("reference.png")
    args = {"path": "reference.png", "x": 0, "y": 0, "width": 4, "height": 3, "name": "detail.png"}
    result = registry.execute("image_crop", json.dumps(args))
    assert f"@@IMAGE:{tmp_path.resolve() / '.screenshots/detail.png'}@@" in result
    assert (tmp_path / ".screenshots/detail.png").is_file()


def test_reference_flag_is_exposed_in_the_model_image(monkeypatch):
    from PIL import Image

    from forchat import registry, tools  # noqa: F401
    from forchat.isolation import workspace_scope
    from forchat.primitives.runtime_images import is_reference

    monkeypatch.setenv("FORCHAT_VISION", "1")
    work = tmpdir()
    Image.new("RGB", (2, 2)).save(work / "reference.png")
    with workspace_scope(work):
        marker = registry.execute("read_image", '{"path":"reference.png","reference":true}')
    assert is_reference(Runtime._image_message(marker))


def test_page_capture_output_uses_bound_workspace(monkeypatch):
    import importlib
    import re
    from types import SimpleNamespace

    from PIL import Image

    from forchat import registry
    from forchat.isolation import workspace_scope

    monkeypatch.setenv("FORCHAT_VISION", "1")
    module = importlib.import_module("forchat.tools.page_screenshot")
    monkeypatch.setattr(module, "_check_url", lambda _url: None)
    monkeypatch.setattr(module, "_browser", lambda: "fixture-browser")

    def capture(command, **_kwargs):
        target = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--screenshot="))
        Image.new("RGB", (40, 20), "white").save(target)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(module.exec_mod, "run_simple", capture)
    work = tmpdir().resolve()
    with workspace_scope(work):
        outputs = [module.page_screenshot("https://fixture.invalid") for _ in range(2)]
        for result in outputs:
            relative = result.partition("图片路径：")[2].split(" ", 1)[0]
            assert relative.startswith(".screenshots/"), result
            marker = registry.execute("read_image", json.dumps({"path": relative}))
            assert marker == f"@@IMAGE:{work / relative}@@"
            assert Runtime._image_message(marker)["content"][1]["type"] == "image_url"
    paths = [Path(re.search(r"@@IMAGE:(.+?)@@", output)[1]) for output in outputs]
    assert all(path.is_file() and path.is_relative_to(work.resolve()) for path in paths), paths
    assert paths[0] != paths[1], "parallel captures must not overwrite evidence within one second"


def test_visual_tools_refuse_unbound_source_output_and_foreign_read(tmp_path, monkeypatch):
    import pytest
    from PIL import Image

    from forchat import registry
    from forchat.isolation import workspace_scope
    from forchat.tools._images import image_output

    source = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(source)
    with pytest.raises(ValueError, match="尚未绑定项目工作树"):
        image_output("page")

    owner = tmp_path / "owner"
    owner.mkdir()
    foreign = tmp_path / "foreign.png"
    Image.new("RGB", (4, 4)).save(foreign)
    with workspace_scope(owner):
        result = registry.execute("read_image", json.dumps({"path": str(foreign)}))
        assert result.startswith("错误：图片路径越界"), result
        with pytest.raises(ValueError, match="当前 Worker 工作树"):
            image_output("page", output=str(foreign))


def test_image_paths_obey_same_workspace_policy_as_reads():
    from forchat.policy import Policy

    work = tmpdir()
    policy = Policy(work)
    args = json.dumps({"reference": str(work.parent / "outside.png"), "candidate": "inside.png"})
    for name in ("image_diff", "image_palette"):
        assert policy.check(name, args), name
    assert policy.check("layout_diff", json.dumps({
        "reference": "https://reference.invalid", "candidate": "https://candidate.invalid",
    })) is None


def test_parallel_image_tools_keep_each_run_workspace():
    import re
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from PIL import Image

    from forchat import registry, tools  # noqa: F401
    from forchat.isolation import workspace_scope

    roots = [tmpdir(), tmpdir()]
    for work, color in zip(roots, ("red", "blue")):
        Image.new("RGB", (20, 20), color).save(work / "same.png")
    barrier = threading.Barrier(2)

    def compare(work):
        with workspace_scope(work):
            barrier.wait(timeout=5)
            output = registry.execute("image_diff", json.dumps({
                "reference": "same.png", "candidate": "same.png",
            }))
        path = Path(re.search(r"@@IMAGE:(.+?)@@", output)[1])
        assert path.is_relative_to(work.resolve()) and path.is_file(), output

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(compare, roots))


def test_image_montage_combines_images() -> None:
    """多图对比压成一张，避免每张图都占多模态上下文。"""
    from PIL import Image

    from forchat import registry, tools  # noqa: F401

    work = tmpdir()
    for name, color in (("a.png", (255, 0, 0)), ("b.png", (0, 0, 255))):
        Image.new("RGB", (40, 20), color).save(work / name)
    old = os.getcwd()
    os.chdir(work)
    try:
        out = registry.execute("image_montage", json.dumps({
            "paths": ["a.png", "b.png"],
            "output": "montage.png",
            "labels": ["ref", "impl"],
        }))
    finally:
        os.chdir(old)
    assert "对照图" in out and (work / "montage.png").is_file(), out


def test_multiple_tool_calls_image_after_tools() -> None:
    """API 要求 assistant(tool_calls) 后连续跟齐 tool 消息；中间插 user 图片会 400。"""
    from PIL import Image

    image = tmpdir() / "shot.png"
    Image.new("RGB", (8, 8), (255, 0, 0)).save(image)
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["read_image", "read_plan", "report"]
    raw["workers"]["root"]["can_spawn"] = []
    raw["workers"]["root"]["hooks"] = {}
    workflow = WorkflowDef.from_dict(
        raw, base_dir=MINIMAL.parent, known_tools={"read_image", "read_plan"})
    responder = TemplateResponder({
        "root": [
            tool_chunks([("read_image", {}), ("read_plan", {})]),
            tool_chunks([("report", {"verdict": "PASS", "summary": "ok"})]),
        ]
    })
    external = {
        "read_image": (
            {"type": "function", "function": {"name": "read_image", "parameters": {}}},
            lambda _raw: f"@@IMAGE:{image}@@",
        )
    }
    old = os.environ.get("FORCHAT_VISION")
    os.environ["FORCHAT_VISION"] = "1"
    try:
        runtime = Runtime(workflow, FakeProvider(responder), tmpdir(), external_tools=external)
        runtime.start("看图")
    finally:
        if old is None:
            os.environ.pop("FORCHAT_VISION", None)
        else:
            os.environ["FORCHAT_VISION"] = old

    root_id = next(iter(runtime.workers))
    messages = (runtime.load_worker_state(root_id) or {}).get("messages") or []
    index = next(i for i, m in enumerate(messages) if len(m.get("tool_calls") or []) == 2)
    roles = [m.get("role") for m in messages[index + 1:index + 4]]
    assert roles == ["tool", "tool", "user"], messages[index:index + 4]
    assert messages[index + 3]["content"][1]["type"] == "image_url"


def test_large_image_is_compressed_for_vision() -> None:
    """超大截图要缩图/转 JPEG，否则视觉 API 会报 unsupported image。"""
    from PIL import Image

    from forchat.primitives import Runtime

    image = tmpdir() / "large.png"
    Image.frombytes("RGB", (2400, 1600), __import__("os").urandom(2400 * 1600 * 3)).save(image)
    assert image.stat().st_size > 1_500_000
    old = os.environ.get("FORCHAT_VISION")
    os.environ["FORCHAT_VISION"] = "1"
    try:
        message = Runtime._image_message(f"@@IMAGE:{image}@@")
    finally:
        if old is None:
            os.environ.pop("FORCHAT_VISION", None)
        else:
            os.environ["FORCHAT_VISION"] = old
    assert message is not None
    url = message["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,"), url[:40]
    assert len(url) < image.stat().st_size * 2


def main() -> int:
    return run("工具消息顺序自检", [
        ("多 tool call 的图片顺序", test_multiple_tool_calls_image_after_tools),
        ("大图压缩", test_large_image_is_compressed_for_vision),
    ])


if __name__ == "__main__":
    raise SystemExit(main())


def test_worker_preview_resizes_large_dimensions_even_when_png_compresses_well(tmp_path, monkeypatch):
    import base64
    import io

    from PIL import Image

    from forchat.primitives.runtime_images import image_message

    path = tmp_path / "wide.png"
    Image.new("RGB", (2400, 1200), "white").save(path)
    original = path.read_bytes()
    assert len(original) < 1_500_000
    monkeypatch.setenv("FORCHAT_VISION", "1")
    message = image_message(f"@@IMAGE:{path}@@")
    url = message["content"][1]["image_url"]["url"]
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as preview:
        assert preview.size == (1280, 640)
    assert path.read_bytes() == original
