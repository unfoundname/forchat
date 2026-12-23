"""Collect the source fixture's traces with local Edge/Chromium on Windows."""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.path.insert(0, str(CASE.parents[2]))
from forchat.tools.page_layout import _launch  # noqa: E402


def capture(output: Path, source: Path) -> None:
    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    viewport = {"width": 960, "height": 640}
    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            page = browser.new_page(viewport=viewport)
            page.goto(source.as_uri())
            page.evaluate("() => document.fonts.ready")
            cdp = page.context.new_cdp_session(page)
            cdp.send("DOM.enable")
            cdp.send("CSS.enable")
            document = cdp.send("DOM.getDocument")["root"]["nodeId"]
            fonts = []
            for selector in ("#heading-word", "#total-word"):
                node = cdp.send("DOM.querySelector", {"nodeId": document, "selector": selector})
                families = cdp.send("CSS.getPlatformFontsForNode", node)["fonts"]
                fonts.append({
                    "selector": selector, "text": page.locator(selector).inner_text(),
                    "declared": page.locator(selector).evaluate("el => getComputedStyle(el).fontFamily"),
                    "rendered": [f["familyName"] for f in families if f["glyphCount"] > 0],
                })
            records = page.locator("#queue li").evaluate_all(
                "els => els.map(el => ({id:el.dataset.id, state:el.dataset.state}))")
            page.keyboard.press("Tab")
            assert page.locator("#next").evaluate("el => el === document.activeElement")
            outline = """el => ({focusVisible: el.matches(':focus-visible'),
                       style: getComputedStyle(el).outlineStyle, width: getComputedStyle(el).outlineWidth})"""
            keyboard = page.locator("#next").evaluate(outline)
            assert keyboard["focusVisible"] and keyboard["style"] == "solid"
            page.screenshot(path=str(output / "keyboard.png"))
            actions = []
            for selector in ("#next", "#row-38", "#row-12", "#history", "#row-49"):
                link = page.locator(selector)
                target = link.get_attribute("href")[1:]
                link.click()
                page.wait_for_function("id => document.querySelector('#opened').textContent === id", arg=target)
                actions.append({"selector": selector, "label": link.inner_text(),
                                "opens": page.locator("#opened").inner_text()})
            page.locator("#next").click()
            pointer = page.locator("#next").evaluate(outline)
            trace = {"source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                     "browser": browser.version, "viewport": viewport, "queue": records, "actions": actions,
                     "fonts": fonts, "focus": {"selector": "#next", "keyboard": keyboard, "pointer": pointer}}
            (output / "trace.json").write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n",
                                                encoding="utf-8")
        finally:
            browser.close()


def prepare_control(output: Path) -> None:
    """Generate the corrected pair using the same public task and independent checker."""
    suite = output / "control"
    case = suite / CASE.name
    seed = case / "seed"
    seed.mkdir(parents=True, exist_ok=False)
    markup = (CASE / "source.html").read_text(encoding="utf-8")
    for before, after in (
        ('id="next" href="#R-12"', 'id="next" href="#R-38"'),
        ('"Fixture Sans", SimSun, serif', '"Fixture Sans", "Microsoft YaHei", sans-serif'),
    ):
        if markup.count(before) != 1:
            raise ValueError(f"Control cannot isolate the intended change: {before}")
        markup = markup.replace(before, after)
    source = case / "source.html"
    source.write_text(markup, encoding="utf-8", newline="\n")
    capture(output, source)
    shutil.copyfile(output / "trace.json", seed / "trace.json")
    shutil.copyfile(CASE / "check.py", case / "check.py")
    shutil.copyfile(CASE.parent / "check_support.py", suite / "check_support.py")
    fixture = json.loads((CASE / "fixture.json").read_text(encoding="utf-8"))
    fixture["expected"]["worker_verdict"] = "PASS"
    (case / "fixture.json").write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    print(case)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--corrected", action="store_true", help="also prepare the corrected evaluation case")
    args = parser.parse_args()
    if args.corrected:
        prepare_control(args.output)
    else:
        capture(args.output, CASE / "source.html")
