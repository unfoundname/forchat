"""Check browser behavior of the original reference frontend."""
from __future__ import annotations

import argparse
import re
import threading
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


@contextmanager
def preview(root):
    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    handler = partial(QuietHandler, directory=str(root))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join(timeout=3)


def check_team(browser, root, evidence=None):
    cards_selector = "#feed-list .video-card"
    with preview(root) as url:
        for width, height in ((1440, 1000), (390, 844)):
            page = browser.new_page(viewport={"width": width, "height": height})
            page.set_default_timeout(4000)
            errors, external = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def keep_local(route):
                if route.request.url.startswith(url):
                    route.continue_()
                else:
                    external.append(route.request.url)
                    route.abort()

            page.route("**/*", keep_local)
            try:
                page.goto(url, wait_until="networkidle")
                cards = page.locator(cards_selector)
                expect(cards).to_have_count(4)
                expect(page.locator("#feed-status")).to_contain_text(re.compile(r"第\s*1\s*/\s*2\s*页"))
                expect(page.locator("#feature-title")).to_have_text("山脊上的一夜")
                expect(page.locator("#ranking-list button").first).to_contain_text("夜班路口")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), f"{width}px 布局横向溢出"
                assert page.locator("#feed-list").evaluate("node => getComputedStyle(node).display") == "grid", "推荐没有网格布局"
                assert page.locator("body").evaluate("node => getComputedStyle(node).backgroundColor") == "rgb(234, 240, 233)", "未使用指定底色"
                for image in page.locator("#feature-image, #feed-list img").all():
                    image.scroll_into_view_if_needed()
                    expect(image).to_have_js_property("complete", True)
                    assert image.evaluate("node => node.naturalWidth > 0"), "本地封面无法解码"
                ratio = cards.first.locator("img").evaluate("node => node.clientWidth / node.clientHeight")
                assert abs(ratio - 16 / 9) < .06, f"{width}px 封面比例与规格不符"
                if evidence is not None:
                    page.evaluate("scrollTo(0,0)")
                    page.screenshot(path=evidence / f"frontend-{width}.png", full_page=True)
                page.locator("#feature-next").click()
                expect(page.locator("#feature-title")).to_have_text("夜班路口")
                page.locator("#feature-prev").click()
                expect(page.locator("#feature-title")).to_have_text("山脊上的一夜")
                page.locator("#feature-open").click()
                expect(page.locator("#detail-title")).to_have_text("山脊上的一夜")
                page.locator("#save-video").click()
                page.keyboard.press("Escape")
                expect(page.locator("#video-dialog")).not_to_be_visible()
                page.reload(wait_until="networkidle")
                page.locator("#show-saved").click()
                expect(cards).to_have_count(1)
                expect(cards.first).to_have_attribute("data-video-id", "ridge")
                cards.first.get_by_role("button").filter(has_text=re.compile(r"^\s*山脊上的一夜\s*$")).click()
                expect(page.locator("#video-dialog")).to_be_visible()
                page.locator("#dialog-close").click()
                expect(page.locator("#video-dialog")).not_to_be_visible()
                page.locator("#home-link").click()
                expect(cards).to_have_count(4)
                page.locator("#feed-next").click()
                expect(cards.first).to_have_attribute("data-video-id", "lake")
                expect(page.locator("#feed-status")).to_contain_text(re.compile(r"第\s*2\s*/\s*2\s*页"))
                page.locator('#categories [data-category="science"]').click()
                expect(cards).to_have_count(2)
                expect(page.locator('#categories [data-category="science"]')).to_have_attribute("aria-pressed", "true")
                page.locator("#home-link").click()
                search = page.locator("#search-input")
                search.fill(" 城市记录社 ")
                search.press("Enter")
                expect(cards).to_have_count(2)
                expect(cards.first).to_have_attribute("data-video-id", "city")
                search.fill("找不到的影片")
                search.press("Enter")
                expect(cards).to_have_count(0)
                expect(page.locator("#feed-status")).to_contain_text("没有")
                assert not errors and not external, f"浏览器错误或外部请求: {errors} {external}"
                print(f"PASS {width}px 轮播、排行、分页、搜索、分类、详情、跨刷新收藏、无溢出")
            finally:
                page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, nargs="?", default=Path.cwd())
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots is not None:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as api:
        browser = api.chromium.launch()
        try:
            check_team(browser, args.project.resolve(), args.screenshots)
        finally:
            browser.close()
