"""Frontend design MCP: deterministic design-system guidance, no external assets."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _common import ok, serve

TOOLS = [
    {"name": "design_tokens", "description": "根据产品气质生成颜色/字体/间距/圆角 token",
     "inputSchema": {"type": "object", "properties": {
         "tone": {"type": "string", "description": "例如 dark-tech / clean-editorial"},
         "primary": {"type": "string", "description": "可选主色 hex"}},
         "required": ["tone"]}},
    {"name": "layout_plan", "description": "给出页面栅格、区块顺序和响应式断点建议",
     "inputSchema": {"type": "object", "properties": {
         "page": {"type": "string", "description": "home / detail / dashboard / form"}},
         "required": ["page"]}},
    {"name": "component_checklist", "description": "列出页面的关键组件与状态清单",
     "inputSchema": {"type": "object", "properties": {
         "page": {"type": "string"}, "has_media": {"type": "boolean"}}}},
]

PALETTES = {
    "dark-tech": {"bg": "#0B0B10", "surface": "#16151D", "text": "#F4F1EA", "muted": "#9B98A5", "accent": "#7C4DFF"},
    "clean-editorial": {"bg": "#FAF9F6", "surface": "#FFFFFF", "text": "#17141F", "muted": "#6E6877", "accent": "#5B3DF5"},
    "warm-product": {"bg": "#FFF8F0", "surface": "#FFFFFF", "text": "#241A14", "muted": "#8A7565", "accent": "#E0603A"},
}


def design_tokens(args: dict) -> str:
    tone = str(args.get("tone") or "dark-tech")
    palette = dict(PALETTES.get(tone, PALETTES["dark-tech"]))
    if args.get("primary"):
        palette["accent"] = str(args["primary"])
    return json.dumps({
        "tone": tone, "colors": palette,
        "type": {"display": "clamp(2rem, 5vw, 4rem)", "body": "1rem/1.6",
                 "family": "system-ui, 'Segoe UI', sans-serif"},
        "space": {"xs": 4, "sm": 8, "md": 16, "lg": 24, "xl": 40, "2xl": 64},
        "radius": {"sm": 6, "md": 12, "lg": 20, "pill": 999},
        "shadow": {"card": "0 12px 40px rgba(0,0,0,.18)"},
        "rules": ["limit accent to actions", "one display size per view", "keep body contrast >= 4.5"],
    }, ensure_ascii=False, indent=2)


def layout_plan(args: dict) -> str:
    page = str(args.get("page") or "detail")
    plans = {
        "home": ["hero", "featured grid", "categories", "recent", "footer"],
        "detail": ["breadcrumb", "media", "title/meta", "actions", "description", "related"],
        "dashboard": ["sidebar", "toolbar", "kpi row", "chart", "table", "activity"],
        "form": ["title", "grouped fields", "validation summary", "primary action"],
    }
    return json.dumps({
        "page": page, "sections": plans.get(page, plans["detail"]),
        "grid": {"max_width": 1280, "columns": 12, "gutter": 24},
        "breakpoints": {"sm": 640, "md": 768, "lg": 1024, "xl": 1280},
        "notes": ["mobile: single column", "desktop: keep primary action visible", "avoid fixed heights for text"],
    }, ensure_ascii=False, indent=2)


def component_checklist(args: dict) -> str:
    page = str(args.get("page") or "detail")
    items = ["header", "content", "empty state", "error state", "loading skeleton"]
    if page == "home":
        items += ["hero", "card grid", "filter bar"]
    elif page == "detail":
        items += ["media viewer", "action bar", "metadata list", "related list"]
    if args.get("has_media"):
        items += ["media fallback", "aspect-ratio container"]
    return json.dumps({"page": page, "components": items,
                       "states": ["default", "hover", "focus", "disabled", "empty", "error"]},
                      ensure_ascii=False, indent=2)


def handle(name: str, args: dict) -> dict:
    if name == "design_tokens":
        return ok(design_tokens(args))
    if name == "layout_plan":
        return ok(layout_plan(args))
    if name == "component_checklist":
        return ok(component_checklist(args))
    return ok(f"unknown tool: {name}", True)


if __name__ == "__main__":
    raise SystemExit(serve("frontend-design", "0.1.0", TOOLS, handle))
