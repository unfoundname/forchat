"""Exercise sampled motion against a real headless browser."""
import hashlib
import json
from pathlib import Path

import pytest

from forchat.tools.page_interact import capture_motion
from forchat.tools.page_layout import _launch


_SCENARIO = {
    "id": "slide",
    "selector": "#track",
    "trigger": {"type": "click", "selector": "#next"},
    "crop_selector": "#stage",
    "sample_ms": [0, 150, 300],
    "settled_ms": 500,
    "assertions": [
        {"at": "before", "property": "x", "min": 39, "max": 41},
        {"at": 150, "property": "x", "min": 70, "max": 205},
        {"at": "after", "property": "x", "min": 239, "max": 241},
    ],
}


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    pytest.importorskip("PIL.Image")
    with playwright.sync_playwright() as driver:
        try:
            instance = _launch(driver)
        except playwright.Error as exc:
            pytest.skip(f"Chromium is unavailable: {exc}")
        try:
            yield instance
        finally:
            instance.close()


@pytest.mark.parametrize("transition,passed", [("transform 380ms linear", True), ("none", False)])
def test_motion_captures_real_intermediate_state_and_keeps_evidence(browser, tmp_path, transition, passed):
    page = browser.new_page(viewport={"width": 640, "height": 400})
    try:
        page.set_content(f"""<style>
            body {{margin:0}}
            #stage {{position:relative; margin-left:40px; width:260px; height:120px; overflow:hidden}}
            #track {{width:50px; height:50px; background:#129; transition:{transition}}}
            #track.moved {{transform:translateX(200px)}}
            </style>
            <button id="next" onclick="document.querySelector('#track').classList.add('moved')">Next</button>
            <div id="stage"><div id="track"></div></div>""")
        result = capture_motion(page, _SCENARIO, tmp_path)
    finally:
        page.close()

    assert result["passed"] is passed, result["failures"]
    assert len(result["frames"]) == 5
    assert result["crop"]["width"] == 260
    if not passed:
        assert any(failure.startswith("150 x:") for failure in result["failures"])
    evidence = Path(result["evidence"])
    recorded = json.loads(evidence.read_text(encoding="utf-8"))
    assert evidence == tmp_path / "slide" / "motion.json"
    assert recorded["measurements"]["150"]["actual_ms"] >= 150
    for frame in recorded["frames"]:
        data = (evidence.parent / frame["file"]).read_bytes()
        assert frame["sha256"] == hashlib.sha256(data).hexdigest()
    montage = (evidence.parent / recorded["montage"]).read_bytes()
    assert montage.startswith(b"\x89PNG\r\n\x1a\n")
    assert recorded["montage_sha256"] == hashlib.sha256(montage).hexdigest()


def test_late_screenshot_cannot_certify_a_timely_browser_measurement(browser, tmp_path, monkeypatch):
    from PIL import Image

    page = browser.new_page(viewport={"width": 320, "height": 200})
    screenshot = page.screenshot
    frame_number = 0

    def slow_transfer(**options):
        nonlocal frame_number
        frame_number += 1
        if frame_number == 2:  # Delay the first post-click PNG, leaving the browser clock running.
            page.wait_for_timeout(650)
        return screenshot(**options)

    monkeypatch.setattr(page, "screenshot", slow_transfer)
    try:
        page.set_content("""<button id="go">Open</button>
            <div id="panel" style="width:60px;height:40px;background:green"></div>
            <script>
            const panel = document.querySelector('#panel');
            document.querySelector('#go').onclick = () => {
                Object.assign(panel.style, {width: '90px', background: 'red'});
                setTimeout(() => Object.assign(panel.style, {width: '60px', background: 'green'}), 450);
            };
            </script>""")
        result = capture_motion(page, {
            "id": "delayed-png", "selector": "#panel", "crop_selector": "#panel",
            "trigger": {"type": "click", "selector": "#go"}, "sample_ms": [30, 120], "settled_ms": 900,
            "assertions": [{"at": 120, "property": "width", "min": 90, "max": 90},
                           {"at": "after", "property": "width", "min": 60, "max": 60}],
        }, tmp_path)
    finally:
        page.close()

    assert result["measurements"]["120"]["value"]["width"] == 90
    late = next(frame for frame in result["frames"] if frame["at"] == "120")
    assert late["captured_between_ms"][0] > 450
    with Image.open(Path(result["evidence"]).parent / late["file"]) as image:
        assert image.convert("RGB").getpixel((8, 8)) == (0, 128, 0)
    assert result["passed"] is False
    assert result["failures"] == []
    assert any("120" in str(issue) for issue in result["capture_issues"])


def test_motion_rejects_untrusted_output_name(tmp_path):
    with pytest.raises(ValueError, match="short ASCII file name"):
        capture_motion(None, {**_SCENARIO, "id": "../outside"}, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_numeric_equals_measures_disabled_opacity(browser, tmp_path):
    page = browser.new_page()
    try:
        page.set_content('<button disabled style="opacity:.5">Send</button>')
        result = capture_motion(page, {
            "id": "disabled-opacity", "selector": "button:disabled",
            "trigger": {"type": "hover", "selector": "button:disabled"},
            "sample_ms": [0], "settled_ms": 300,
            "assertions": [{"at": "after", "property": "opacity", "equals": 0.5}],
        }, tmp_path)
        assert result["measurements"]["after"]["value"]["opacity"] == 0.5
        assert not result["failures"]
    finally:
        page.close()


def test_motion_flags_transient_border_outline_and_shadow_between_requested_frames(browser, tmp_path):
    from PIL import Image

    page = browser.new_page(viewport={"width": 640, "height": 400})
    properties = {"border_width": {"max": 0}, "outline_width": {"max": 0}, "box_shadow": {"equals": "none"}}
    scenario = {
        **_SCENARIO, "sample_ms": [0, 200, 340], "settled_ms": 480,
        "assertions": [
            {"at": at, "property": prop, **limits}
            for at in ("before", 200, "after", "throughout")
            for prop, limits in properties.items()
        ],
    }
    try:
        page.set_content("""<style>
            #stage { width:40px; height:350px; }
            #track { width:16px; height:220px; margin:10px; background:#349; border:0 solid red; }
            #track.active { animation:pulse 360ms linear; }
            @keyframes pulse {
                0%, 15%, 45%, 100% { border-width:0; outline:0; box-shadow:none; }
                20%, 40% { border-width:2px; outline:3px solid blue; box-shadow:0 0 3px black; }
            }
            </style>
            <button id="next"><span>Next</span></button>
            <div id="stage"><div id="track"></div></div>
            <script>
            document.querySelector('#next').addEventListener('click', event => {
                if (!event.isTrusted) return;
                document.querySelector('#track').classList.add('active');
            });
            </script>""")
        result = capture_motion(page, scenario, tmp_path)
        assert page.locator("#track").evaluate("element => element.classList.contains('active')")
    finally:
        page.close()

    assert not result["passed"]
    assert len(result["failures"]) == len(properties), result["failures"]
    for prop in properties:
        assert any(failure.startswith(f"throughout {prop} at ") for failure in result["failures"])
    assert "timeline" not in result
    evidence = json.loads(Path(result["evidence"]).read_text(encoding="utf-8"))
    assert evidence["timeline"][-1]["actual_ms"] >= scenario["settled_ms"]
    assert evidence["timeline_count"] == len(evidence["timeline"])
    assert evidence["measurements"]["200"]["value"]["border_width"] == 0
    with Image.open(result["montage"]) as montage:
        assert montage.width == 1080 and montage.height <= 2048


def test_motion_accepts_declared_keyboard_focus_indicator(browser, tmp_path):
    page = browser.new_page(viewport={"width": 640, "height": 400})
    scenario = {
        "id": "keyboard-focus",
        "selector": "#next",
        "trigger": {"type": "hover", "selector": "#track"},
        "sample_ms": [30, 120],
        "settled_ms": 240,
        "assertions": [
            {"at": "before", "property": "focus_visible", "equals": True},
            {"at": "throughout", "property": "focus_visible", "equals": True},
            {"at": "throughout", "property": "outline_width", "min": 2, "max": 2},
        ],
    }
    try:
        page.set_content("""<style>
            #next:focus-visible { outline:2px solid teal; }
            #track { margin:20px; width:80px; height:80px; background:gray; }
            </style>
            <button id="next">Next</button>
            <div id="track"></div>""")
        page.keyboard.press("Tab")
        result = capture_motion(page, scenario, tmp_path)
    finally:
        page.close()

    assert result["passed"], result["failures"]
    assert result["measurements"]["after"]["value"]["focus_visible"] is True


def test_motion_detects_same_width_stroke_changes(browser, tmp_path):
    page = browser.new_page(viewport={"width": 640, "height": 400})
    appearance = {
        "border_top_color": "rgb(10, 20, 30)",
        "border_right_style": "solid",
        "outline_color": "rgb(50, 60, 70)",
        "outline_style": "solid",
    }
    scenario = {
        **_SCENARIO, "id": "stroke", "sample_ms": [0, 210, 340], "settled_ms": 480,
        "assertions": [
            {"at": at, "property": prop, "equals": value}
            for at in ("before", 210, "after", "throughout")
            for prop, value in appearance.items()
        ] + [
            {"at": "throughout", "property": "border_width", "min": 2, "max": 2},
            {"at": "throughout", "property": "outline_width", "min": 1, "max": 1},
        ],
    }
    try:
        page.set_content("""<style>
            #stage { width:280px; height:120px; padding:12px; }
            #track {
                width:60px; height:48px; background:#aef;
                border:2px solid rgb(10, 20, 30); outline:1px solid rgb(50, 60, 70);
            }
            #track.active { animation:stroke 360ms linear; }
            @keyframes stroke {
                0%, 15%, 45%, 100% {
                    border-top-color:rgb(10, 20, 30); border-right-style:solid;
                    outline-color:rgb(50, 60, 70); outline-style:solid;
                }
                22%, 36% {
                    border-top-color:rgb(120, 30, 45); border-right-style:dashed;
                    outline-color:rgb(110, 25, 45); outline-style:dotted;
                }
            }
            </style>
            <button id="next" onclick="document.querySelector('#track').classList.add('active')">Next</button>
            <div id="stage"><div id="track"></div></div>""")
        result = capture_motion(page, scenario, tmp_path)
    finally:
        page.close()

    failures = result["failures"]
    assert not result["passed"] and len(failures) == len(appearance), failures
    for prop in appearance:
        assert any(failure.startswith(f"throughout {prop} at ") for failure in failures)
