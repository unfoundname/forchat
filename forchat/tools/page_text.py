"""page_text：用无头浏览器导出网页正文，供"必须出现这些文案"的确定性检查。"""
from __future__ import annotations

import shutil
import tempfile
from html.parser import HTMLParser
from pathlib import Path

from .. import exec as exec_mod
from ..registry import tool
from ._candidate_browser import document, static_preview, strict
from ._page_dom import document_from_dump
from .page_layout import _check_url
from .page_screenshot import _browser, _navigation_error


class _BodyText(HTMLParser):
    """Extract body text nodes from a rendered DOM dump, omitting code and inert templates."""

    def __init__(self):
        super().__init__()
        self.in_body = False
        self.hidden = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.in_body = True
        elif self.in_body and tag in ("script", "style", "template", "noscript"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag == "body":
            self.in_body = False
        elif self.in_body and tag in ("script", "style", "template", "noscript"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if self.in_body and not self.hidden:
            self.parts.append(data)


@tool(
    description="用无头浏览器打开网页并提取正文文本（去掉 HTML 标签），"
                "传已运行的 http/https 预览 url 或工作区内静态 HTML 的 path。参考图片用 read_image。",
    params={
        "url": "网页地址",
        "path": "静态 HTML 的工作区路径；使用时省略 url，无需启动服务",
        "max_chars": "最多返回多少字符，默认 8000",
    },
)
def page_text(url: str = "", max_chars: int = 8000, path: str = "") -> str:
    url = str(url).strip()
    if path and url:
        return "错误：url 与 path 只填一项。"
    if path:
        try:
            with static_preview(path) as page:
                return _limited_text(page.locator("body").inner_text().strip(), max_chars)
        except Exception as exc:
            detail = str(exc).partition("\n")[0]
            return f"错误：无法读取静态 HTML：{detail}"
    if problem := _check_url(url):
        return problem
    if strict.get():
        try:
            text = document(url, text=True).strip()
            return _limited_text(text, max_chars)
        except Exception as exc:
            return f"错误：候选未就绪或无法读取正文：{exc}"
    browser = _browser()
    if not browser:
        return "错误：没有找到 Edge/Chrome，无法提取网页正文"

    profile = Path(tempfile.mkdtemp(prefix="forchat-dom-"))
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
    if proc.returncode != 0:
        return f"错误：无头浏览器取 DOM 失败（rc={proc.returncode}）：{(proc.stderr or '')[-300:]}"
    try:
        html = document_from_dump(url, proc.stdout)
    except ValueError as exc:
        return f"错误：{exc}"
    parser = _BodyText()
    parser.feed(html)
    parser.close()
    text = " ".join(" ".join(parser.parts).split())
    return _limited_text(text, max_chars)


def _limited_text(text, max_chars):
    try:
        limit = max(200, int(max_chars))
    except (TypeError, ValueError):
        limit = 8000
    if not text:
        return "错误：页面没有可提取的正文"
    suffix = "" if len(text) <= limit else f"\n...（截断，共 {len(text)} 字符）"
    return text[:limit] + suffix
