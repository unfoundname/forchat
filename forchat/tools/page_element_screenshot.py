"""page_element_screenshot：按 CSS selector 截取页面元素，保留元素区域的真实渲染。"""
from __future__ import annotations

import json

from ..registry import tool
from ._candidate_browser import navigate
from ._images import image_output, image_result
from .page_layout import _check_url, _launch, _platform_fonts


def capture_element(page, selector, name="", hide="", output="", *, include_fonts=False):
    if not isinstance(selector, str) or "@@" in selector or any(ord(c) < 32 for c in selector):
        return "错误：元素截图需要单行 CSS selector"
    page.wait_for_selector(selector, state="attached", timeout=15000)
    # 同一 selector 可能先匹配到离屏骨架；挑第一个真正可见的，必要时往下滚。
    locator = page.locator(selector)
    element = None
    for _attempt in range(3):
        for index in range(min(locator.count(), 80)):
            candidate = locator.nth(index)
            if candidate.is_visible():
                element = candidate
                break
        if element is not None:
            break
        page.mouse.wheel(0, 900)
        page.wait_for_timeout(600)
    if element is None:
        return (f"错误：元素 {selector} 没有可见实例"
                f"（count={locator.count()}）；可能被懒加载/遮挡")
    element.scroll_into_view_if_needed(timeout=5000)
    page.wait_for_timeout(400)
    box = element.bounding_box() or {}
    if not box or box.get("width", 0) <= 0 or box.get("height", 0) <= 0:
        return (f"错误：元素 {selector} 不可见/无尺寸 "
                f"(box={box})；可能需要滚动或等懒加载")
    target = image_output("el", name=name, output=output)
    style = f"{hide} {{ visibility: hidden !important; }}" if hide else None
    font_info = ""
    if include_fonts:
        page.wait_for_function("document.fonts.status === 'loaded'", timeout=5000)
        font_info = json.dumps({"platformFonts":_platform_fonts(page, selector, index=index),
                                "font_sample_index":index}, ensure_ascii=False) + "\n"
    element.screenshot(path=str(target), style=style)
    return (f"{font_info}元素 {selector} {int(box.get('width', 0))}x"
            f"{int(box.get('height', 0))} -> {image_result(target)}")


@tool(
    description="用 Playwright 截取网页中某个 CSS selector 的元素（header/卡片/图标行），"
                "保存 PNG 并返回图像标记；用于组件级参考裁图。",
    params={
        "url": "网页地址",
        "selector": "CSS 选择器，例如 .bili-header__bar",
        "name": "输出文件名（可选）",
        "width": "视口宽度，默认 1920",
        "height": "视口高度，默认 1080",
        "hide": "截图前隐藏的 CSS selector，多个用逗号分隔（避免透明 header 被烘进 banner）",
        "output": "可选保存路径（相对当前 worker 工作区）；不传则写 .screenshots/",
    },
)
def page_element_screenshot(url: str, selector: str, name: str = "",
                            width: int = 1920, height: int = 1080,
                            hide: str = "", output: str = "") -> str:
    problem = _check_url(url)
    if problem:
        return problem
    if not str(selector or "").strip():
        return "错误：selector 不能为空"
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "错误：未安装 playwright，无法截取元素"
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            try:
                page = browser.new_page(viewport={"width": int(width), "height": int(height)})
                navigate(page, url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(800)
                return capture_element(page, selector, name, hide, output)
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        return f"错误：元素截图失败：{type(exc).__name__}: {exc}"
