"""page_outline：导出网页的语义结构（landmark/标题层级），用于布局结构对比。"""
from __future__ import annotations

import json
import shutil
import tempfile
from html.parser import HTMLParser

from .. import exec as exec_mod
from ._candidate_browser import navigate, strict, document
from ._page_dom import document_from_dump
from ..registry import tool
from .page_layout import _check_url, _launch
from .page_screenshot import _browser, _navigation_error

LANDMARKS = {"header", "nav", "main", "aside", "footer", "section", "form", "table"}
HEADINGS = {"h1", "h2", "h3"}
WATCH = LANDMARKS | HEADINGS
NAVIGATION_LIMIT = 30
NAVIGATION_JS = """
limit => {
  const links = new Map();
  for (const node of document.querySelectorAll('nav a[href], [role="navigation"] a[href]')) {
    if (!/^https?:/i.test(node.href) || !node.getClientRects().length ||
        getComputedStyle(node).visibility !== 'visible') continue;
    const text = (node.innerText || node.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!text) continue;
    const row = {text: text.slice(0, 100), url: node.href};
    const key = JSON.stringify(row);
    if (links.has(key)) continue;
    if (links.size === limit) return {navigation: [...links.values()], navigation_truncated: true};
    links.set(key, row);
  }
  return {navigation: [...links.values()], navigation_truncated: false};
}
"""


class _Outline(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.stack: list[tuple[str, int, list[str]]] = []
        self.lines: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.depth += 1
        if tag in WATCH:
            self.stack.append((tag, self.depth, []))
        elif self.stack:
            self.stack[-1][2].append("")

    def handle_data(self, data):
        if self.stack:
            self.stack[-1][2].append(data)

    def handle_endtag(self, tag):
        if self.stack:
            name, depth, texts = self.stack[-1]
            if name == tag:
                text = " ".join(" ".join(texts).split())
                kind = "heading" if name in HEADINGS else "landmark"
                self.lines.append(f"{'  ' * min(depth, 8)}{kind}:{name}"
                                  + (f" | {text[:80]}" if text else ""))
                self.stack.pop()
        self.depth = max(0, self.depth - 1)


def _outline(html: str) -> str:
    parser = _Outline()
    parser.feed(html)
    if len(parser.lines) > 80:
        return "\n".join([*parser.lines[:80], "...（截断）"])
    return "\n".join(parser.lines)


def _navigation_outline(url: str) -> str:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        return "错误：读取导航与 HTTP 状态需要 playwright（pip install playwright）"

    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            try:
                page = browser.new_page()
                response = navigate(page, url, wait_until="domcontentloaded", timeout=15000)
                if problem := _check_url(page.url):
                    return problem
                document = {"url": page.url, "status": response.status if response else None,
                            "title": page.title(), **page.evaluate(NAVIGATION_JS, NAVIGATION_LIMIT),
                            "outline": _outline(page.content())}
                if response and response.url != page.url:
                    document["document_url"] = response.url
                return json.dumps(document, ensure_ascii=False)
            finally:
                browser.close()
    except (Error, ValueError) as exc:
        return f"错误：无头浏览器取导航失败：{str(exc).splitlines()[0]}"


@tool(
    description="用无头浏览器导出网页语义结构（header/nav/main/section/h1-h3 的顺序与文本）。"
                "include_navigation=true 时返回 JSON，含浏览器当前 URL、主文档 HTTP 状态、标题和可见导航链接。"
                "只支持 http/https，默认拒绝内网。",
    params={"url": "网页地址", "include_navigation": "可选，取导航链接和主文档 HTTP 状态"},
)
def page_outline(url: str, include_navigation: bool = False) -> str:
    url = str(url).strip()
    if problem := _check_url(url):
        return problem
    if include_navigation:
        return _navigation_outline(url)
    if strict.get():
        try:
            return _outline(document(url)) or "错误：页面没有可识别的 landmark/标题"
        except Exception as exc:
            return f"错误：候选未就绪或无法导出结构：{exc}"
    browser = _browser()
    if not browser:
        return "错误：没有找到 Edge/Chrome，无法导出结构"

    profile = tempfile.mkdtemp(prefix="forchat-outline-")
    command = [
        browser, "--headless=new", "--disable-gpu", "--no-first-run",
        "--no-default-browser-check", f"--user-data-dir={profile}",
        "--dump-dom", url,
    ]
    try:
        proc = exec_mod.run_simple(command, scrub=False, timeout=90)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if problem := _navigation_error(proc):
        return problem
    if proc.returncode != 0 and not (proc.stdout or "").strip():
        return f"错误：无头浏览器取结构失败（rc={proc.returncode}）：{(proc.stderr or '')[-300:]}"
    try:
        html = document_from_dump(url, proc.stdout)
    except ValueError as exc:
        return f"错误：{exc}"
    return _outline(html) or "错误：页面没有可识别的 landmark/标题"
