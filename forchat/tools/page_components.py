"""page_components：提取候选 UI 组件（语义块 + 重复卡片组），交给 planner 判断。

不是"按坐标切图"：这里给 agent 一个可审阅的组件候选清单（selector/职责/位置/
重复组），由 agent 决定真正的组件边界；截图/裁图再用 selector 精确取。
"""
from __future__ import annotations

import json

from ..registry import tool
from ..text import clip_text
from ._candidate_browser import navigate
from .page_layout import _check_url, _launch

EXTRACT_JS = """
(filter) => {
  const pathFor = (el) => {
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement) {
      let part = node.tagName.toLowerCase();
      if (node.id) {
        parts.unshift(part + '#' + CSS.escape(node.id));
        break;
      }
      const cls = (typeof node.className === 'string' ? node.className : '')
        .trim().split(/\\s+/).filter(Boolean)[0];
      if (cls) part += '.' + CSS.escape(cls);
      const parent = node.parentElement;
      if (parent) {
        const same = Array.from(parent.children)
          .filter(x => x.tagName === node.tagName);
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(node) + 1) + ')';
      }
      parts.unshift(part);
      node = parent;
    }
    return parts.join(' > ');
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const components = [];
  const groups = [];
  const seen = new Set();
  for (const el of document.querySelectorAll(filter || '*')) {
    if (!visible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const cls = (typeof el.className === 'string' ? el.className : '');
    const interesting = ['header','nav','main','aside','footer','section','form','ul','ol']
      .includes(tag) || /(header|nav|banner|card|list|grid|item|video|channel|search)/i.test(cls);
    if (!filter && !interesting) continue;
    const r = el.getBoundingClientRect();
    const selector = pathFor(el);
    if (seen.has(selector)) continue;
    seen.add(selector);
    components.push({
      tag, selector, cls: cls.slice(0, 100),
      rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
      text: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 100),
      children: el.children.length,
    });
    if (components.length >= 60) break;
  }
  for (const parent of document.querySelectorAll(filter || 'main, section, ul, ol, div')) {
    if (!visible(parent)) continue;
    const kids = Array.from(parent.children).filter(visible);
    if (kids.length < 3) continue;
    const buckets = {};
    for (const kid of kids) {
      const key = kid.tagName + '|' + (typeof kid.className === 'string' ? kid.className : '');
      (buckets[key] ||= []).push(kid);
    }
    for (const [key, items] of Object.entries(buckets)) {
      if (items.length < 3) continue;
      const r = items[0].getBoundingClientRect();
      groups.push({
        parent_selector: pathFor(parent),
        item_selector: pathFor(items[0]),
        tag: items[0].tagName.toLowerCase(),
        count: items.length,
        item_rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
        text: (items[0].innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 80),
      });
      if (groups.length >= 12) break;
    }
  }
  return {title: document.title, viewport: [innerWidth, innerHeight],
          components, groups};
}
"""


@tool(
    description="提取网页的候选 UI 组件（landmark/语义块）和重复卡片组；"
                "返回 selector、位置、文本、重复数量，交给 planner 判断组件边界。",
    params={"url": "网页地址", "width": "视口宽度，默认 1920",
            "height": "视口高度，默认 1080"},
)
def page_components(url: str, width: int = 1920, height: int = 1080) -> str:
    problem = _check_url(url)
    if problem:
        return problem
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "错误：未安装 playwright，无法提取组件"
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            try:
                page = browser.new_page(viewport={"width": int(width), "height": int(height)})
                navigate(page, url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(800)
                data = page.evaluate(EXTRACT_JS)
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        return f"错误：组件提取失败：{type(exc).__name__}: {exc}"
    return clip_text(json.dumps(data, ensure_ascii=False), 20000, "page_components JSON")
