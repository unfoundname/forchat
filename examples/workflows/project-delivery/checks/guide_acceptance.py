"""Check real drawer motion and keyboard behavior against a locally launched project."""
from __future__ import annotations

import argparse
import json
import platform
import runpy
import tempfile
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from forchat.check_evidence import _digest, candidate_fingerprints
from forchat.tools.page_interact import capture_motion
from forchat.tools.page_layout import _launch
from forchat.tools import visual_reuse


TOGGLE = '[data-testid="guide-toggle"]'
DRAWER = '[data-testid="guide-drawer"]'
CLOSE = '[data-testid="guide-close"]'
VIEWPORTS = ((1440, 1000), (390, 844))


@contextmanager
def preview(root: Path, kind: str):
    if kind == "python":
        running_app = runpy.run_path(str(root / "acceptance.py"))["running_app"]
        with tempfile.TemporaryDirectory(prefix="forchat-guide-") as temp:
            with running_app(root, Path(temp) / "state.sqlite3") as url:
                yield url.rstrip("/") + "/"
    else:
        static_preview = runpy.run_path(str(root / "browser_acceptance.py"))["preview"]
        with static_preview(root) as url:
            yield url


def motion_scenario(identifier, selector, midpoint_x, *, opening):
    high = {"min": 0.95}
    low = {"max": 0.05}
    return {
        "id": identifier,
        "selector": DRAWER,
        "trigger": {"type": "click", "selector": selector},
        "sample_ms": [0, 100, 160, 260],
        "settled_ms": 480,
        "assertions": [
            {"at": "before", "property": "opacity", **(low if opening else high)},
            {"at": 160, "property": "opacity", "min": 0.05, "max": 0.95},
            {"at": 160, "property": "x", **midpoint_x},
            {"at": "after", "property": "opacity", **(high if opening else low)},
            {"at": "throughout", "property": "border_width", "max": 0},
        ],
    }


def midpoint_bounds(drawer):
    closed_x, panel_width, viewport_width = drawer.evaluate("""el => {
        const { x, width } = el.getBoundingClientRect();
        return [x, width, innerWidth];
    }""")
    open_x = viewport_width - panel_width
    assert closed_x - open_x > 30, "Guide must start at least 30 pixels right of its open position"
    margin = min(20, (closed_x - open_x) / 10)
    return closed_x, {"min": open_x + margin, "max": closed_x - margin}


@contextmanager
def local_page(browser, url, width, height, *, reduced_motion="no-preference"):
    context = browser.new_context(
        viewport={"width": width, "height": height}, reduced_motion=reduced_motion,
        locale="en-US", device_scale_factor=1, color_scheme="light",
    )
    page = context.new_page()
    page.set_default_timeout(6000)
    violations = []
    page.on("pageerror", lambda error: violations.append(str(error)))

    def stay_local(route):
        if route.request.url.startswith(url):
            route.continue_()
        else:
            violations.append(f"External request: {route.request.url}")
            route.abort()

    page.route("**/*", stay_local)
    try:
        page.goto(url, wait_until="domcontentloaded")
        yield page, violations
    finally:
        context.close()


def verify_drawer(browser, url, width, height, evidence_dir):
    with local_page(browser, url, width, height) as (page, violations):
        toggle, drawer, close = (page.locator(selector) for selector in (TOGGLE, DRAWER, CLOSE))
        expect(toggle).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(drawer).to_have_attribute("role", "dialog")
        expect(drawer).to_have_attribute("aria-modal", "true")
        expect(drawer).to_have_attribute("aria-hidden", "true")
        label = drawer.get_attribute("aria-labelledby")
        assert label, "Guide drawer lacks an accessible title"
        assert drawer.locator(f"[id={label!r}]").text_content().strip(), "Guide title is empty"
        assert toggle.get_attribute("aria-controls") == drawer.get_attribute("id"), "Guide toggle does not identify the drawer"
        closed_x, midpoint_x = midpoint_bounds(drawer)
        opened = capture_motion(page, motion_scenario(f"guide-{width}-open", TOGGLE, midpoint_x, opening=True), evidence_dir)
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(drawer).to_have_attribute("aria-hidden", "false")
        expect(close).to_be_focused()
        opened_x = drawer.evaluate("el => el.getBoundingClientRect().x")
        assert closed_x - opened_x > 30, "Guide did not slide in from the right"
        assert drawer.evaluate("el => Math.abs(innerWidth - el.getBoundingClientRect().right) <= 2"), "Open guide is not anchored to the right edge"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "Guide introduces horizontal overflow"
        closed = capture_motion(page, motion_scenario(f"guide-{width}-close", CLOSE, midpoint_x, opening=False), evidence_dir)
        expect(drawer).to_have_attribute("aria-hidden", "true")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_be_focused()
        toggle.press("Enter")
        expect(close).to_be_focused()
        close.press("Shift+Tab")
        assert drawer.evaluate("el => el.contains(document.activeElement)"), "Shift+Tab left the open guide"
        page.keyboard.press("Escape")
        expect(toggle).to_be_focused()
        expect(drawer).to_have_attribute("aria-hidden", "true")
        assert not violations, f"Browser errors or external requests: {violations}"
        if not opened["passed"] or not closed["passed"]:
            reasons = [reason for result in (opened, closed)
                       for reason in (*result["failures"], *result["capture_issues"])]
            return f"{width}px: {reasons}", []
        print(f"PASS {width}px: drawer moves and fades through intermediate positions, focus, Escape, no overflow", flush=True)
        files = []
        for result in (opened, closed):
            trace = Path(result["evidence"])
            files.extend([trace, Path(result["montage"]), *(trace.parent / frame["file"] for frame in result["frames"])])
        return None, files


def verify_reduced_motion(browser, url):
    with local_page(browser, url, 390, 844, reduced_motion="reduce") as (page, violations):
        toggle, drawer = page.locator(TOGGLE), page.locator(DRAWER)
        toggle.click()
        expect(drawer).to_have_attribute("aria-hidden", "false")
        assert drawer.evaluate("""el => {
            const style = getComputedStyle(el);
            const ms = value => Number.parseFloat(value) * (value.endsWith('ms') ? 1 : 1000);
            return [...style.transitionDuration.split(','), ...style.animationDuration.split(',')]
                .every(value => ms(value.trim()) <= 50);
        }"""), "Guide animates despite prefers-reduced-motion: reduce"
        assert not violations, f"Reduced-motion browser errors or external requests: {violations}"
        print("PASS reduced motion: drawer honors prefers-reduced-motion", flush=True)


def drawer_case_key(root, kind, browser, width, height, config, config_path):
    if not config:
        return None
    data_files = config.get("data_files")
    font_file = config.get("fonts_manifest")
    if (not isinstance(data_files, list) or not data_files or not isinstance(font_file, str)
            or not all(isinstance(name, str) and name for name in data_files)):
        return None
    scope = json.loads((root / "intake.json").read_text(encoding="utf-8"))["acceptance"]
    data = candidate_fingerprints(root, data_files)
    fonts = candidate_fingerprints(root, [font_file])
    tool_dir = Path(visual_reuse.__file__).parent
    runner = candidate_fingerprints(tool_dir, ["_motion.py", "image_montage.py", "visual_reuse.py"])
    if not data or not fonts or not runner:
        return None
    return visual_reuse.visual_case_key(
        root, {"script": Path(__file__).relative_to(root).as_posix(), "args": [kind]},
        scene={"id": f"guide-{width}-drawer"},
        environment={
            "browser": browser.browser_type.name, "browser_version": browser.version,
            "platform": platform.platform(), "viewport": {"width": width, "height": height},
            "locale": "en-US", "device_scale_factor": 1, "color_scheme": "light",
            "reduced_motion": "no-preference", "mode": kind + "-local-headless",
            "fonts_sha256": _digest(fonts), "data_sha256": _digest(data),
            "runner_sha256": _digest({"tools": runner, "playwright": version("playwright")}),
        },
        baseline_files=[
            *(name for name in scope.get("baseline_files", []) if (root / name).resolve() != config_path),
            *data_files, font_file,
        ],
        candidate_files=scope["candidate_files"], timeout_seconds=scope["timeout_seconds"],
    )


def verify_viewport(root, kind, browser, url, width, height, evidence, config, config_path):
    key = drawer_case_key(root, kind, browser, width, height, config, config_path)
    previous_cases = config.get("previous")
    previous = previous_cases.get(str(width)) if isinstance(previous_cases, dict) else None
    if visual_reuse.read_reusable_visual_result(root, previous, key):
        print(f"REUSED {width}px: {previous['path']}", flush=True)
        return None
    failure, files = verify_drawer(browser, url, width, height, evidence)
    if not failure and key and key == drawer_case_key(root, kind, browser, width, height, config, config_path):
        proof = visual_reuse.visual_pass_record(root, key, [file.relative_to(root).as_posix() for file in files])
        if proof is not None:
            record = evidence / f"guide-{width}-pass.json"
            record.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
            print(f"VISUAL_PASS {width}px: {record.relative_to(root).as_posix()}", flush=True)
    return failure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("python", "static"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--visual-proof-config", help="workspace-relative frozen visual proof inputs")
    args = parser.parse_args()
    root = args.root.resolve()
    config = {}
    config_path = None
    if args.visual_proof_config:
        config_path = (root / args.visual_proof_config).resolve()
        if not config_path.is_relative_to(root):
            parser.error("visual proof config must be inside the workspace")
        selected = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(selected, dict):
            config = selected
    evidence_root = root / ("reports/visual-proof" if config else ".forchat-evidence")
    evidence_root.mkdir(parents=True, exist_ok=True)
    evidence = Path(tempfile.mkdtemp(prefix="guide-", dir=evidence_root))
    print(f"GUIDE_EVIDENCE {evidence.relative_to(root).as_posix()}", flush=True)
    failures = []
    with preview(root, args.kind) as url, sync_playwright() as api:
        browser = _launch(api)
        try:
            for width, height in VIEWPORTS:
                try:
                    failure = verify_viewport(root, args.kind, browser, url, width, height, evidence, config, config_path)
                    if failure:
                        failures.append(failure)
                except AssertionError as exc:
                    failures.append(f"{width}px: {exc}")
            verify_reduced_motion(browser, url)
        finally:
            browser.close()
    if failures:
        raise SystemExit("FAIL guide acceptance\n" + "\n".join(failures))
    print("PASS guide acceptance", flush=True)


if __name__ == "__main__":
    main()
