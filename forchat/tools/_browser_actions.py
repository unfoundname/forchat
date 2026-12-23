"""Operate the authorized view of one worker's live Playwright page."""
import json

from ..check_evidence import candidate_fingerprints
from ..isolation import workspace
from ..registry import REGISTRY
from ..secrets_runtime import redact_secrets
from ..text import clip_text
from .page_interact import _interactive_page, _prepare_actions, page_interact, perform_step
from .page_layout import _check_url, measure_layout
from .page_text import _limited_text


def _open(session, options):
    url, path = options.get("url"), options.get("path")
    prior = session.entry
    if not url and not path and prior:
        url, path = prior[:2]
    if bool(url) == bool(path):
        raise ValueError("首次打开请提供 path 或 url 其中一项。")
    if url and (problem := _check_url(url)):
        raise ValueError(problem)
    width = int(options.get("width", prior[2] if prior else 1920))
    height = int(options.get("height", prior[3] if prior else 1080))
    motion = options.get("reduced_motion", prior[4] if prior else None)
    key = url or "", path or "", width, height, motion
    files = session.rendered.get("files")
    current = not path or (files and session.rendered.get("complete")
                           and candidate_fingerprints(workspace(), list(files)) == files)
    same_entry = prior and prior[:2] == key[:2] and prior[4] == motion
    if (options.pop("reset", False) or not same_entry or not current or not session.page
            or session.page.is_closed()):
        session.reset()
        session.page = session.resources.enter_context(_interactive_page(
            url, path, {"width":width, "height":height}, session.note_error, motion,
            session.rendered if path else None, interactive=session.interactive, session=session))
        session.entry = key
        session.page.wait_for_timeout(options.get("settle_ms", 800))
    else:
        if prior[2:4] != (width, height):
            session.page.set_viewport_size({"width": width, "height": height})
            session.entry = key
        if options.get("settle_ms"):
            session.page.wait_for_timeout(options["settle_ms"])
    if url and (problem := _check_url(session.page.url)):
        session.reset()
        raise ValueError(problem)
    return session.page


def _selector(options):
    selector = options.get("selector", "")
    if "selectors" in options:
        selectors = options["selectors"]
        if selector or not isinstance(selectors, list) or not selectors or not all(
                isinstance(s, str) and s.strip() for s in selectors):
            raise ValueError("使用 selector 或非空 selectors 数组，任选其一")
        selector = ", ".join(selectors)
    return selector


def _layout(page, options):
    fonts = options.get("include_fonts", False)
    selector = _selector(options)
    if fonts and not selector:
        selector = page.evaluate("""() => {
          const el = [...document.querySelectorAll('body, body *')].find(e =>
            e.getClientRects().length && getComputedStyle(e).visibility === 'visible' &&
            [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()));
          const chain = [];
          for (let node = el; node && node !== document.body; node = node.parentElement) {
            chain.unshift(':nth-child(' + (Array.prototype.indexOf.call(node.parentElement.children, node) + 1) + ')');
          }
          return ['body', ...chain].join(' > ');
        }""")
    result = measure_layout(page, selector, fonts, unique=False)
    if fonts:
        result["font_sample_selector"] = selector
    return result


def _public(session, value):
    for secret in sorted(session.private, key=len, reverse=True):
        value = value.replace(secret, "«redacted»")
    return redact_secrets(value)


def _text(session, page, options):
    selector = _selector(options) or "body"
    values = page.locator(selector).all_inner_texts()
    text = _public(session, "\n".join(v.strip() for v in values if v.strip()))
    return _limited_text(text, options.get("max_chars", 8000))


def _navigation(session, page):
    from .page_outline import NAVIGATION_JS, NAVIGATION_LIMIT
    return {**page.evaluate(NAVIGATION_JS, NAVIGATION_LIMIT), "url":page.url, "title":page.title(),
            "status":session.response.status if session.response else None}


def _observe(session, name, options):
    page = _open(session, options)
    if name in ("page_interact", "page_screenshot"):
        url, path, width, height, motion = session.entry
        hide = options.pop("hide_scrollbars", False)
        style = page.add_style_tag(content="::-webkit-scrollbar{display:none}") if hide else None
        try:
            extra = {"selector", "include_fonts", "max_chars", "include_navigation"}
            args = {k:v for k,v in options.items() if k not in extra}
            result = page_interact(**{"actions": [], **args, "url":url, "path":path, "width":width, "height":height,
                                      "reduced_motion":motion, "settle_ms":0})
            if extra.intersection(options) and result.startswith("{"):
                head, newline, marks = result.partition("\n")
                merged = json.loads(head)
                if "selector" in options or "include_fonts" in options:
                    merged = {**_layout(page, options), **merged}
                if "max_chars" in options:
                    merged["text"] = _text(session, page, options)
                if options.get("include_navigation"):
                    merged.update(_navigation(session, page))
                return json.dumps(merged, ensure_ascii=False) + newline + marks
            return result
        finally:
            if style:
                style.evaluate("el=>el.remove()")
    selector = options.get("selector", "")
    if name in ("page_layout", "page_text") and "actions" in options:
        if not session.interactive or not isinstance(options["actions"], list):
            raise ValueError("需要交互权限和 actions 动作数组")
        _selector(options)
        for index, action in enumerate(_prepare_actions(options["actions"])):
            try:
                perform_step(page, action, session.private, session)
            except ValueError as exc:
                raise ValueError(f"actions[{index}]：{exc}") from exc
    if name == "page_layout":
        result = _layout(page, options)
    elif name == "page_text":
        result = {"text": _text(session, page, options)}
    elif name == "page_components":
        from .page_components import EXTRACT_JS
        result = page.evaluate(EXTRACT_JS, _selector(options))
    elif name == "page_outline":
        from .page_outline import _outline
        outline = _outline(page.content())
        if outline and "max_chars" in options:
            outline = _limited_text(outline, options["max_chars"])
        result = {"outline": outline}
        if options.get("include_navigation"):
            result.update(_navigation(session, page))
    elif name == "page_element_screenshot":
        from .page_element_screenshot import capture_element
        if not selector:
            raise ValueError("元素截图需要 selector")
        return capture_element(page, selector, options.get("name", ""), options.get("hide", ""),
                               options.get("output", ""),include_fonts=options.get("include_fonts",False))
    else:
        raise ValueError("当前模板没有这项浏览器操作。")
    result["page_error_count"] = len(session.errors)
    if name in ("page_components", "page_layout"):
        limit = min(20000, max(200, int(options.get("max_chars", 20000))))
        if "title" in result:
            result["title"] = result["title"][:limit//4]
        while len(json.dumps(result, ensure_ascii=False)) > limit:
            items = result["nodes"] if name == "page_layout" else result["groups"] or result["components"]
            if not items:
                break
            items.pop()
            result["truncated"] = True
    return clip_text(json.dumps(result, ensure_ascii=False), 20000, "browser")


def use_page(session, name, raw):
    try:
        options = json.loads(raw)
        fields = set(REGISTRY[name].parameters["properties"]) | {"path", "url", "reset", "width", "height", "settle_ms"}
        if name == "page_layout":
            fields.update(("selectors", "max_chars"))
        if name in ("page_components", "page_text"):
            fields.update(("selector", "selectors", "max_chars"))
        if name in ("page_layout", "page_text") and session.interactive:
            fields.add("actions")
        if name == "page_outline":
            fields.add("max_chars")
        if name == "page_interact":
            fields.update(("hide_scrollbars","selector","include_fonts","include_navigation","max_chars"))
        if name == "page_element_screenshot":
            fields.add("include_fonts")
        if set(options) - fields:
            raise ValueError("该动作不支持 " + ", ".join(sorted(set(options) - fields)))
        settle = options.get("settle_ms", 800)
        if type(settle) is not int or not 0 <= settle <= 30000:
            raise ValueError("settle_ms 需要 0 至 30000 的整数毫秒数")
        result = _observe(session, name, options)
    except Exception as exc:
        result = f"错误：浏览器操作失败，{type(exc).__name__}: {exc}"
    return _public(session, result)
