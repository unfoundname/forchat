"""page_screenshot：用无头浏览器截网页（不弹出浏览器窗口）。

临时输出使用本机浏览器。指定路径或本机浏览器静默退出且无 PNG 时，用 Playwright 核对主文档后截取。

- 网页地址只支持 http/https，项目 HTML 可用 path 离线预览；
- 默认拒绝内网地址（复用 web_fetch 的 SSRF 判断），测试可设 FORCHAT_WEB_ALLOW_PRIVATE=1；
- 需要本机安装 Edge 或 Chrome；找不到时明确报错。
"""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from .. import exec as exec_mod
from ..atomic_file import write_atomic_bytes
from ._candidate_browser import navigate, static_preview, strict
from ..registry import tool
from ._images import image_output, image_result
from .page_layout import _check_url, _launch

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _browser() -> str | None:
    for name in ("msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    for path in BROWSERS:
        if Path(path).is_file():
            return path
    return None


def _navigation_error(proc) -> str | None:
    # Chromium can exit successfully after a main-document navigation failure.
    # Inspect the complete diagnostic before noisy browser logs are shortened.
    failed = re.search(r"Page load failed:\s*(net::ERR_[A-Z0-9_]+)", proc.stderr or "")
    if failed:
        return (f"错误：浏览器无法加载目标页面（{failed[1]}）。"
                "请使用已启动并核对过的预览入口；静态 HTML 可传 path。")
    return None


def _capture_static(path, width, height, hide_scrollbars, output):
    if output and Path(output).suffix.lower() != ".png":
        return "错误：截图输出路径必须以 .png 结尾"
    if width <= 0 or height <= 0:
        return "错误：截图视口宽高必须为正整数"
    try:
        from playwright.sync_api import Error
    except ImportError:
        return "错误：离线截图需要 playwright（pip install playwright）"
    try:
        target = image_output("page", output=output)
        # Chromium's flag works with scripts disabled, unlike add_style_tag.
        with static_preview(path, viewport={"width": width, "height": height},
                            hide_scrollbars=hide_scrollbars) as page:
            png = page.screenshot(timeout=15000)
        write_atomic_bytes(target, png)
    except (Error, OSError, ValueError) as exc:
        detail = str(exc).partition("\n")[0]
        return f"错误：无法截图静态 HTML：{detail}"
    return f"网页已截取 {path}（静态 HTML，{width}x{height}） {image_result(target)}"


def _capture_named(url: str, width: int, height: int, hide_scrollbars: bool, output: str) -> str:
    if output and Path(output).suffix.lower() != ".png":
        return "错误：截图输出路径必须以 .png 结尾"
    if width <= 0 or height <= 0:
        return "错误：截图视口宽高必须为正整数"
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        return "错误：核验截图需要 playwright（pip install playwright）"

    try:
        target = image_output("page", output=output)
        with sync_playwright() as pw:
            browser = _launch(pw, hide_scrollbars=hide_scrollbars)
            try:
                page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
                requested = page.evaluate("url => new URL(url).href", url)
                response = navigate(page, url, wait_until="load", timeout=15000)
                if response is None:
                    return "错误：目标页面没有主文档 HTTP 回执"
                status = response.status
                if page.url != requested:
                    return f"错误：页面跳转至 {page.url}（HTTP {status}），未保存截图"
                if not response.ok:
                    return f"错误：页面 HTTP {status}，未保存截图"
                png = page.screenshot(timeout=15000)
                if page.url != requested:
                    return f"错误：截图期间页面跳转至 {page.url}，未保存截图"
            finally:
                browser.close()
        write_atomic_bytes(target, png)
    except (Error, OSError, ValueError) as exc:
        detail = str(exc).partition("\n")[0]
        return f"错误：核验截图失败：{detail}"
    return f"网页已截取 {requested}（HTTP {status}，{width}x{height}） {image_result(target)}"


@tool(
    description="用无头浏览器截图。传已运行的 http/https 预览 url，或传项目内静态 HTML 的 path（二选一）。"
                "静态 HTML 离线渲染，不启动项目；参考图片用 read_image。URL 默认拒绝内网。"
                "指定 output 或本机浏览器无输出时，核对主文档状态和最终 URL 后保存截图。",
    params={
        "url": "网页地址",
        "path": "静态 HTML 的工作区路径；使用时省略 url，无需启动服务",
        "width": "视口宽度，默认 1920（1080P）",
        "height": "视口高度，默认 1080",
        "hide_scrollbars": "是否隐藏滚动条，默认 true；做滚动条质感对比时传 false",
        "output": "可选，当前工作树内的 .png 路径；省略时写入当前工作树的 .screenshots/",
    },
)
def page_screenshot(url: str = "", width: int = 1920, height: int = 1080,
                    hide_scrollbars: bool = True, output: str = "", path: str = "") -> str:
    url = str(url).strip()
    if path and url:
        return "错误：url 与 path 只填一项。"
    if path:
        return _capture_static(path, int(width), int(height), hide_scrollbars, output)
    if problem := _check_url(url):
        return problem
    if output or strict.get():
        return _capture_named(url, int(width), int(height), hide_scrollbars, output)
    browser = _browser()
    if not browser:
        return "错误：没有找到 Edge/Chrome，无法做无头网页截图"

    width, height = max(320, int(width)), max(240, int(height))
    try:
        out = image_output("page")
    except (OSError, ValueError) as exc:
        return f"错误：{exc}"
    profile = Path(tempfile.mkdtemp(prefix="forchat-page-"))
    command = [
        browser, "--headless=new", "--disable-gpu",
        *(["--hide-scrollbars"] if hide_scrollbars else []),
        "--no-first-run", "--no-default-browser-check",
        f"--user-data-dir={profile}",
        f"--window-size={width},{height}",
        f"--screenshot={out.resolve()}", url,
    ]
    try:
        proc = exec_mod.run_simple(command, scrub=False, timeout=90)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if problem := _navigation_error(proc):
        return problem
    if not out.is_file() or out.stat().st_size == 0:
        if proc.returncode == 0:
            return _capture_named(url, width, height, hide_scrollbars, str(out))
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        return f"错误：无头截图失败（rc={proc.returncode}）：{tail}"
    return f"网页已截取 {image_result(out)}"
