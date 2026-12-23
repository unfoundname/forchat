"""page_layout / layout_diff：用 Playwright 读真实 DOM 几何与 computed style。

截图只能说明"看起来不一样"；这里给出可判定的布局指标：
landmark 的框（x/y/w/h）、顺序、背景色/文字色/字号/字体。
需要 `pip install playwright`，默认用系统 Edge（channel=msedge）；没有时回退到
Playwright 自带 Chromium（需 `python -m playwright install chromium`）。
"""
from __future__ import annotations

import json
import os
from urllib.parse import urlparse

from ..registry import tool
from ..text import clip_text
from ._candidate_browser import navigate
from ._images import image_output
from .web_fetch import blocked_host

EXTRACT_JS = """
(selector) => {
  const tags = ['header','nav','main','aside','footer','section','h1','h2','h3','form'];
  const nodes = [];
  const selected = document.querySelectorAll(selector || '*');
  for (const [matchIndex, el] of selected.entries()) {
    const tag = el.tagName.toLowerCase();
    if (!selector && !tags.includes(tag)) continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) continue;
    const s = getComputedStyle(el);
    if (selector && (s.visibility !== 'visible' || s.opacity === '0')) continue;
    nodes.push({
      tag,
      ...(selector ? {matchIndex} : {}),
      text: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 80),
      box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
      style: {
        background: s.backgroundColor,
        color: s.color,
        fontSize: s.fontSize,
        fontFamily: s.fontFamily.split(',')[0].replace(/["']/g, '').trim(),
        ...(selector ? {fontFamilyStack: s.fontFamily} : {}),
        display: s.display,
      },
    });
    if (nodes.length >= 80) break;
  }
  const doc = document.documentElement;
  const body = document.body;
  const ds = getComputedStyle(doc);
  return {
    title: document.title,
    viewport: [innerWidth, innerHeight],
    ...(selector ? {selector_match_count: selected.length} : {}),
    scroll: {
      scrollWidth: doc.scrollWidth,
      scrollHeight: doc.scrollHeight,
      clientWidth: doc.clientWidth,
      clientHeight: doc.clientHeight,
      bodyScrollWidth: body ? body.scrollWidth : 0,
      bodyScrollHeight: body ? body.scrollHeight : 0,
      overflowX: ds.overflowX,
      overflowY: ds.overflowY,
    },
    background_images: (() => {
      const found = [];
      for (const el of document.querySelectorAll('*')) {
        if (!(el instanceof HTMLElement)) continue;
        const r = el.getBoundingClientRect();
        if (r.width * r.height < 2000) continue;
        const s = getComputedStyle(el);
        if (!s.backgroundImage || s.backgroundImage === 'none') continue;
        found.push({
          tag: el.tagName.toLowerCase(),
          cls: (typeof el.className === 'string' ? el.className : '').slice(0, 80),
          rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
          image: s.backgroundImage.slice(0, 160),
        });
        if (found.length >= 40) break;
      }
      return found;
    })(),
    text_stats: {
      textLength: (body ? body.innerText : '').trim().length,
      h3: document.querySelectorAll('h3').length,
      links: document.querySelectorAll('a[href]').length,
      images: document.querySelectorAll('img').length,
    },
    nodes,
  };
}
"""


def _check_url(url: str) -> str | None:
    from ..run_previews import preview_access

    parsed = urlparse(str(url).strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ("错误：只支持 http/https URL。参考图片用 read_image；"
                "工作区静态 HTML 用 page_screenshot 或 page_text 的 path 参数。")
    permitted = preview_access(parsed)
    if permitted is False:
        return ("错误：预览不属于当前工作树，或版本已经改变。请在本树用 bash 的 preview 参数"
                "启动或复用预览，按返回的 urls 打开，不要沿用其他工作树的端口。")
    if permitted is None and blocked_host(parsed.hostname):
        return (f"错误：拒绝访问内网/本机地址 {parsed.hostname}"
                "（测试可设 FORCHAT_WEB_ALLOW_PRIVATE=1）")
    return None


def _launch(pw, *, hide_scrollbars=False):
    from ..automation_media import FAKE_DEVICE
    channel = os.environ.get("FORCHAT_PLAYWRIGHT_CHANNEL", "msedge")
    args = [FAKE_DEVICE]
    if hide_scrollbars:
        args.append("--hide-scrollbars")
    try:
        return pw.chromium.launch(channel=channel, headless=True, args=args)
    except Exception:
        return pw.chromium.launch(headless=True, args=args)


def _platform_fonts(page, selector: str, *, index=None) -> dict:
    """Report actual glyph usage from Chromium for one selected element."""
    session = page.context.new_cdp_session(page)
    try:
        session.send("DOM.enable")
        session.send("CSS.enable")
        root = session.send("DOM.getDocument", {"depth": 0})["root"]["nodeId"]
        matches = session.send("DOM.querySelectorAll", {"nodeId": root, "selector": selector})["nodeIds"]
        if (index is None and len(matches) != 1) or not 0 <= (index or 0) < len(matches):
            raise RuntimeError("读取实绘字体时选择器已不能唯一定位元素")
        usage = session.send("CSS.getPlatformFontsForNode", {"nodeId": matches[index or 0]})["fonts"]
        used = sorted((font for font in usage if font["glyphCount"] > 0),
                      key=lambda font: -font["glyphCount"])
        return {"source": "CSS.getPlatformFontsForNode", "fonts": used[:8], "totalFaces": len(used)}
    finally:
        session.detach()


def measure_layout(page, selector="", include_fonts=False, *, unique=True):
    if include_fonts:
        if not selector:
            raise ValueError("实绘字体需要能唯一定位一个元素的 selector")
        page.wait_for_function("document.fonts.status === 'loaded'", timeout=5000)
    result = page.evaluate(EXTRACT_JS, selector)
    if selector and unique and (result["selector_match_count"] != 1 or len(result["nodes"]) != 1):
        raise RuntimeError(
            f"选择器 {selector!r} 必须在每页唯一匹配一个可见元素；"
            f"实际匹配 {result['selector_match_count']} 个，可测 {len(result['nodes'])} 个。"
            + ("本次从新页面打开 URL，之前交互打开的弹层不会保留；请核对入口和初始状态。"
               if unique and not result["selector_match_count"] else
               "请使用所属区域与控件标识缩小范围，并确认该状态下控件可见。")
        )
    if include_fonts:
        if not result["nodes"]:
            raise ValueError(f"没有可见元素可测量实绘字体：{selector}")
        first = result["nodes"][0]
        first["platformFonts"] = _platform_fonts(page, selector,index=None if unique else first["matchIndex"])
        if not unique:
            result["font_sample_index"] = first["matchIndex"]
    for node in result["nodes"]:
        node.pop("matchIndex",None)
    return result


def capture_layout(url: str, width: int = 1920, height: int = 1080, selector: str = "",
                   include_fonts: bool = False) -> dict:
    """返回 {title, viewport, nodes:[{tag,text,box,style}]}；失败抛 RuntimeError。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - 取决于环境
        raise RuntimeError("当前 ForChat Python 环境缺少 Playwright，请安装项目的 browser 依赖。") from exc

    problem = _check_url(url)
    if problem:
        raise RuntimeError(problem)
    if include_fonts and not selector:
        raise ValueError("测量实绘字体需要 selector，请选择含文字的具体元素")
    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            page = browser.new_page(viewport={"width": int(width), "height": int(height)})
            navigate(page, url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(800)
            return measure_layout(page, selector, include_fonts)
        finally:
            browser.close()


def compare_layouts(reference_url: str, candidate_url: str,
                    width: int = 1920, height: int = 1080, selector: str = "") -> dict:
    options = {"selector": selector} if selector else {}
    ref = capture_layout(reference_url, width, height, **options)
    cand = capture_layout(candidate_url, width, height, **options)
    box_tolerance = 0 if selector else 4
    ref_nodes = ref.get("nodes") or []
    cand_nodes = cand.get("nodes") or []

    ref_tags = [node["tag"] for node in ref_nodes]
    cand_tags = [node["tag"] for node in cand_nodes]
    order_mismatch = ref_tags != cand_tags

    box_diffs = []
    for index, (left, right) in enumerate(zip(ref_nodes, cand_nodes)):
        if left["tag"] != right["tag"]:
            box_diffs.append({"index": index, "reason": "tag", "reference": left["tag"],
                              "candidate": right["tag"]})
            continue
        deltas = [right["box"][i] - left["box"][i] for i in range(4)]
        if any(abs(value) > box_tolerance for value in deltas):
            box_diffs.append({
                "index": index, "tag": left["tag"], "text": left["text"][:40],
                "delta_xywh": deltas, "reference": left["box"], "candidate": right["box"],
            })
    style_diffs = []
    for index, (left, right) in enumerate(zip(ref_nodes, cand_nodes)):
        if left["tag"] != right["tag"]:
            continue
        changed = {}
        for key in ("background", "color", "fontSize", "fontFamily"):
            if left["style"].get(key) != right["style"].get(key):
                changed[key] = [left["style"].get(key), right["style"].get(key)]
        if changed:
            style_diffs.append({"index": index, "tag": left["tag"],
                                "text": left["text"][:40], "changed": changed})

    ref_scroll = ref.get("scroll") or {}
    cand_scroll = cand.get("scroll") or {}
    scroll_diff = {
        key: [ref_scroll.get(key), cand_scroll.get(key)]
        for key in ("scrollWidth", "scrollHeight", "clientWidth", "clientHeight",
                    "overflowX", "overflowY")
        if ref_scroll.get(key) != cand_scroll.get(key)
    }
    overflow = {
        "reference_x": bool(ref_scroll.get("scrollWidth", 0)
                            > ref_scroll.get("clientWidth", 0) + 1),
        "candidate_x": bool(cand_scroll.get("scrollWidth", 0)
                            > cand_scroll.get("clientWidth", 0) + 1),
        "reference_y": bool(ref_scroll.get("scrollHeight", 0)
                            > ref_scroll.get("clientHeight", 0) + 1),
        "candidate_y": bool(cand_scroll.get("scrollHeight", 0)
                            > cand_scroll.get("clientHeight", 0) + 1),
    }

    return {
        "reference_url": reference_url,
        "candidate_url": candidate_url,
        "viewport": [int(width), int(height)],
        **({"selector": selector} if selector else {}),
        "box_tolerance": box_tolerance,
        "reference_title": ref.get("title", ""),
        "candidate_title": cand.get("title", ""),
        "reference_nodes": len(ref_nodes),
        "candidate_nodes": len(cand_nodes),
        "order_mismatch": order_mismatch,
        "reference_order": ref_tags,
        "candidate_order": cand_tags,
        "reference_scroll": ref_scroll,
        "candidate_scroll": cand_scroll,
        "scroll_diff": scroll_diff,
        "overflow": overflow,
        "box_diffs": box_diffs[:30],
        "style_diffs": style_diffs[:30],
    }


def _summary(result: dict) -> str:
    lines = [
        f"布局对比 viewport={result['viewport']}："
        f"节点 {result['reference_nodes']} vs {result['candidate_nodes']}",
    ]
    if result.get("selector"):
        lines.append(f"局部比较：selector={result['selector']}")
    if result["order_mismatch"]:
        lines.append("结构顺序不一致：")
        lines.append(f"  参考: {', '.join(result['reference_order']) or '（空）'}")
        lines.append(f"  实现: {', '.join(result['candidate_order']) or '（空）'}")
    else:
        lines.append("结构顺序：一致")
    ref_scroll = result.get("reference_scroll") or {}
    cand_scroll = result.get("candidate_scroll") or {}
    lines.append(
        f"滚动：参考 scroll={ref_scroll.get('scrollWidth')}x{ref_scroll.get('scrollHeight')} "
        f"overflowX={ref_scroll.get('overflowX')} | "
        f"实现 scroll={cand_scroll.get('scrollWidth')}x{cand_scroll.get('scrollHeight')} "
        f"overflowX={cand_scroll.get('overflowX')}"
    )
    overflow = result.get("overflow") or {}
    if overflow.get("candidate_x"):
        lines.append("⚠ 实现页存在横向溢出（scrollWidth > clientWidth）")
    if overflow.get("candidate_y") and not overflow.get("reference_y"):
        lines.append("⚠ 实现页出现参考页没有的纵向滚动")
    if result.get("scroll_diff"):
        lines.append("滚动指标差异：" + ", ".join(
            f"{key} {old}->{new}" for key, (old, new)
            in result["scroll_diff"].items()))
    if result["box_diffs"]:
        lines.append(f"几何差异 {len(result['box_diffs'])} 处（前 8）：")
        for item in result["box_diffs"][:8]:
            if item.get("reason") == "tag":
                lines.append(f"  #{item['index']} tag {item['reference']} -> {item['candidate']}")
            else:
                lines.append(f"  #{item['index']} <{item['tag']}> {item['text']!r} "
                             f"Δxywh={item['delta_xywh']}")
    else:
        lines.append(f"几何差异：0（容差 {result.get('box_tolerance', 4)}px）")
    if result["style_diffs"]:
        lines.append(f"样式差异 {len(result['style_diffs'])} 处（前 8）：")
        for item in result["style_diffs"][:8]:
            changes = "; ".join(f"{key}: {old} -> {new}"
                                for key, (old, new) in item["changed"].items())
            lines.append(f"  #{item['index']} <{item['tag']}> {changes}")
    else:
        lines.append("样式差异：0（背景/文字色/字号/字体）")
    return "\n".join(lines)


@tool(
    description="用 Playwright 读取网页的 DOM 布局：landmark 框、顺序、背景色/文字色/字号/字体。"
                "返回 JSON；用于布局与设计 token 审计。",
    params={
        "url": "网页地址",
        "width": "视口宽度，默认 1920（1080P）",
        "height": "视口高度，默认 1080",
        "selector": "可选 CSS 选择器，仅测量唯一匹配的可见元素。",
        "include_fonts": "选择一个含文字的具体元素时可设 true。fontFamilyStack 是 CSS 字体栈，"
                         "platformFonts 列出浏览器在该节点测得的实绘字体和字形数，最多八种；空表表示未测到字形。",
    },
)
def page_layout(url: str, width: int = 1920, height: int = 1080, selector: str = "",
                include_fonts: bool = False) -> str:
    try:
        result = capture_layout(url, width, height, selector=selector, include_fonts=include_fonts)
    except Exception as exc:  # noqa: BLE001 - 统一回执
        return f"错误：{exc}"
    return clip_text(json.dumps(result, ensure_ascii=False), 12000, "page_layout JSON")


@tool(
    description="用 Playwright 对比参考页与实现页的 DOM 布局/样式：节点顺序、landmark 框、"
                "背景色/文字色/字号/字体差异，并保存 JSON 报告。",
    params={
        "reference": "参考页 URL",
        "candidate": "实现页 URL",
        "width": "视口宽度，默认 1920（1080P）",
        "height": "视口高度，默认 1080",
        "selector": "可选 CSS 选择器，同一选择器必须在两页各唯一匹配一个可见元素。局部几何差值按像素报告。",
    },
)
def layout_diff(reference: str, candidate: str,
                width: int = 1920, height: int = 1080, selector: str = "") -> str:
    try:
        result = compare_layouts(reference, candidate, width, height, selector=selector)
    except Exception as exc:  # noqa: BLE001
        return f"错误：{exc}"
    out = image_output("layout", suffix="json")
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return _summary(result) + f"\n布局报告：{out.resolve()}"
