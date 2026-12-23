"""page_interact：Playwright 交互验收（点击/悬停/滚动/等待），用于按钮和无限滚动。"""
from __future__ import annotations

import json
from contextlib import contextmanager, nullcontext
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from ..atomic_file import write_atomic_bytes
from ..frontend_probe import REDUCED_MOTION_PREFERENCES
from ..registry import tool
from ..secrets_runtime import redact_secrets
from ..subproc import check_cancelled
from ..worker_browser import active_browser
from ..workflows.dispatch_paths import (
    CHECKPOINT_NUMBERING,
    checkpoint_map,
    checkpoint_path,
    checkpoint_spec,
)
from ._candidate_browser import navigate, static_preview
from ._images import image_output, image_result
from ._motion import capture_motion
from .page_layout import _check_url, _launch

_ACTION_TIMEOUT = 8000


def _prepare_actions(actions: list[dict]) -> list[dict]:
    prepared = []
    for index, raw in enumerate(actions):
        label = f"actions[{index}]"
        if not isinstance(raw, dict):
            raise ValueError(f"{label} 必须是对象")
        kind = str(raw.get("type") or "").strip()
        if kind == "keyboard":
            kind = "press"
        if kind not in ("click", "hover", "fill", "type", "press", "scroll", "wait", "reload", "goto"):
            raise ValueError(f"{label} 不支持 type={kind!r}")
        action = {**raw, "type": kind}
        if kind in ("click", "hover", "fill", "type") or (kind == "press" and "selector" in raw):
            if not isinstance(raw.get("selector"), str) or not raw["selector"].strip():
                raise ValueError(f"{label} 需要非空 selector")
        field = {"fill": "value", "type": "text", "press": "key", "goto": "url"}.get(kind)
        if kind == "press" and action.get("key") == " ":
            action["key"] = "Space"
        if field and (not isinstance(action.get(field), str) or (kind in ("press", "goto") and not action[field].strip())):
            raise ValueError(f"{label}.{field} 需要{'非空' if kind in ('press', 'goto') else ''}字符串")
        try:
            action["wait_ms"] = max(0, min(5000, int(raw.get("wait_ms", 300))))
            if kind == "wait":
                action["ms"] = max(0, min(10000, int(raw.get("ms", 500))))
            if kind == "scroll":
                action["y"] = int(raw.get("y", 0))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{label} 的时间或滚动距离须为整数") from exc
        prepared.append(action)
    return prepared


def _input_control(page, selector):
    target = page.locator(selector)
    target.wait_for(state="visible", timeout=_ACTION_TIMEOUT)
    if target.evaluate(
        "el => !!el.control || el.matches('input, textarea, select') || el.isContentEditable",
        timeout=_ACTION_TIMEOUT,
    ):
        return target
    # A test ID is often attached to the container of a single input.
    # Never choose between multiple fields or fall back to an unrelated one.
    fields = target.locator("input:visible, textarea:visible, select:visible, [contenteditable=true]:visible")
    count = fields.count()
    if count != 1:
        raise ValueError(f"该选择器内有 {count} 个可见输入控件，请提供唯一输入框的 selector")
    return fields


def _action_hint(page, action, *, ambiguous=False):
    """Show actionable targets, without form contents or guessing which one to click."""
    try:
        matches = page.locator(action["selector"]) if ambiguous else page.locator("body")
        selectors = matches.evaluate_all(r"""(matches, ambiguous) => {
          const hints = new Set();
          const controls = 'input,textarea,select,[contenteditable=true],button,[data-testid],[role=button]';
          const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
          function describe(el) {
            if (!visible(el) || el.matches('input[type=password],input[type=hidden]')) return;
            const name = el.localName;
            const options = [];
            for (const attr of ['data-testid','aria-label','placeholder','title','id']) {
              const label = el.getAttribute(attr);
              if (label && /^[\p{L}\p{N}_ .…:-]{1,48}$/u.test(label)) options.push(name+'['+attr+'="'+label+'"]');
            }
            for (const cls of el.classList) {
              if (/^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(cls)) options.push(name+'.'+cls);
            }
            for (const prefix of ['', '[role=dialog] ', 'dialog[open] ', 'form ', 'nav ', 'aside ', 'main ']) {
              for (const part of [...options, name]) {
                const candidate = prefix + part;
                const found = document.querySelectorAll(candidate);
                if (found.length===1 && found[0]===el) { hints.add(candidate); return; }
              }
            }
          }
          const preferred = ambiguous ? matches : document.querySelectorAll('dialog[open] :is('+controls+'),[role=dialog] :is('+controls+')');
          const rest = [...document.querySelectorAll(controls)].sort((a,b)=>Number(a.matches('button'))-Number(b.matches('button')));
          for (const el of [...preferred,...rest].slice(0,120)) {
            describe(el);
            if (hints.size>=16) break;
          }
          return [...hints];
        }""", ambiguous)
        return "。当前可见控件 " + "、".join(selectors) if selectors else ""
    except Exception:
        return ""  # A navigation may have removed the page that caused the failure.


def perform_step(page, action, private_values, session):
    check_cancelled()
    try:
        _perform_action(page, action, private_values)
    except Exception as exc:
        # Keep Playwright's private form values and DOM excerpts out of errors.
        issue = str(exc).partition("\n")[0]
        if "strict mode violation" in issue:
            issue += "。先核对匹配项，限定父元素或在 selector 末尾加 >> nth=序号（从 0 起）"
        if session:
            issue += "。当前页面保留失败前的操作，从入口重做整段请传 reset=true"
        hints = _action_hint(page, action, ambiguous="strict mode violation" in issue)
        raise ValueError(f"{type(exc).__name__}: {issue}{hints}") from exc


def _change_page(page, action):
    current = urlsplit(page.url)
    target = page.evaluate("value => new URL(value, location.href).href", action.get("url") if action["type"] == "goto" else page.url)
    dest = urlsplit(target)
    if (dest.scheme not in ("http", "https") or dest.username is not None
            or (dest.scheme, dest.netloc) != (current.scheme, current.netloc)):
        raise ValueError("goto 只允许当前页面的同源地址")
    options = {"wait_until":"domcontentloaded", "timeout":_ACTION_TIMEOUT}
    response = page.reload(**options) if action["type"] == "reload" else navigate(page, target, **options)
    final = urlsplit(page.url)
    if (final.scheme, final.netloc) != (current.scheme, current.netloc):
        raise ValueError("跳转后的页面与原页面不同源")
    if response is not None and not response.ok:
        raise ValueError(f"主文档返回 HTTP {response.status}")
    if response is not None and (session := active_browser()):
        session.response = response


def _perform_action(page, action: dict, private_values: set[str]) -> None:
    kind = action["type"]
    if kind == "wait":
        page.wait_for_timeout(action["ms"])
        return
    if kind in ("goto", "reload"):
        _change_page(page, action)
    elif kind in ("click", "hover"):
        target = page.locator(action["selector"])
        getattr(target, kind)(timeout=_ACTION_TIMEOUT)
    elif kind in ("fill", "type"):
        target = _input_control(page, action["selector"])
        value = action["value"] if kind == "fill" else action["text"]
        if value and target.evaluate("el => (el.control || el).type === 'password'", timeout=_ACTION_TIMEOUT):
            private_values.add(value)
        if kind == "fill" and target.evaluate("el => (el.control || el).tagName === 'SELECT'", timeout=_ACTION_TIMEOUT):
            target.select_option(value=value, timeout=_ACTION_TIMEOUT)
        elif kind == "fill":
            target.fill(value, timeout=_ACTION_TIMEOUT)
        else:
            if not target.is_editable(timeout=_ACTION_TIMEOUT):
                raise ValueError("逐字输入需要可编辑的控件")
            target.press_sequentially(value, timeout=_ACTION_TIMEOUT)
    elif kind == "press":
        if "selector" in action:
            page.locator(action["selector"]).press(action["key"], timeout=_ACTION_TIMEOUT)
        else:
            page.keyboard.press(action["key"])
    else:
        page.evaluate("(y) => window.scrollTo(0, y)", action["y"])
    page.wait_for_timeout(action["wait_ms"])


@contextmanager
def _interactive_page(url, path, viewport, on_error, reduced_motion, rendered, *, interactive=True, session=None):
    if path:
        with static_preview(path, viewport=viewport, interactive=interactive,
                            on_error=on_error, reduced_motion=reduced_motion, rendered=rendered) as page:
            yield page
        return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            page = browser.new_page(viewport=viewport)
            if reduced_motion is not None:
                page.emulate_media(reduced_motion=reduced_motion)
            page.on("pageerror", on_error)
            response = navigate(page, url, wait_until="domcontentloaded", timeout=30000)
            if session:
                session.response = response
            if response is not None and response.status >= 400:
                raise ValueError(f"候选入口返回 HTTP {response.status}，尚未执行交互动作")
            yield page
        finally:
            browser.close()


def _observe(page, selectors, reduced_motion, public_text):
    info = page.evaluate(
        """({selectors, preference}) => {
          const counts = {};
          const styles = {};
          for (const s of selectors || []) {
            try {
              const matches = document.querySelectorAll(s);
              counts[s] = matches.length;
              if (preference && matches.length === 1) {
                const css = getComputedStyle(matches[0]);
                styles[s] = {animationName: css.animationName, animationDuration: css.animationDuration,
                  transitionDuration: css.transitionDuration, backgroundImage: css.backgroundImage.slice(0, 300)};
              }
            }
            catch (e) { counts[s] = null; }
          }
          return {
            ...(preference ? {reduced_motion: {requested: preference,
              matches_reduce: matchMedia('(prefers-reduced-motion: reduce)').matches, styles}} : {}),
            url: location.href, title: document.title,
            scrollY: window.scrollY, scrollHeight: document.documentElement.scrollHeight,
            innerHeight: window.innerHeight, counts: counts,
            text: (document.body.innerText || '').slice(0, 600),
          };
        }""",
        {"selectors": selectors or [], "preference": reduced_motion},
    )
    for field in ("url", "title", "text"):
        info[field] = public_text(info[field])
    return info


def _checkpoint_targets(checkpoints, actions, final, motion):
    if checkpoints is None:
        return {}
    targets, seen = {}, set()
    for path, index in checkpoint_map(checkpoints).items():
        if index != "final" and (type(index) is not int or not 0 <= index <= len(actions)):
            if not actions:
                raise ValueError("actions 为空。拍当前画面直接填截图名即可，指定序号只能用 0。")
            raise ValueError(f"截图动作序号应在 0 到 {len(actions)} 之间，本次动作尚未执行。"
                             "只截操作结果可直接填截图名。" + CHECKPOINT_NUMBERING)
        path = checkpoint_path(path, index, actions, str(final) if final and final not in seen else "", motion)
        if (not isinstance(path, str) or Path(path).suffix.lower() != ".png" or ".." in Path(path).parts
                or "@@" in path or any(ord(ch) < 32 for ch in path)):
            raise ValueError("checkpoints 需要 .screenshots/ 下的 PNG 路径")
        target = image_output("interact", output=path, screenshots_only=True)
        if target in seen:
            raise ValueError("不同状态请使用不同的截图文件")
        seen.add(target)
        if index == "final" and motion is None:
            index = len(actions)
        targets.setdefault(index, []).append(target)
    return targets


def _capture(page, group, observed, after, errors):
    """Read one frame, even if several names or the final output refer to it."""
    data = page.screenshot(full_page=False, timeout=15000)
    digest = sha256(data).hexdigest()
    records = []
    for target in group:
        record = {**observed, "after":after, "sha256":digest, "page_error_count":errors, "screenshot":str(target)}
        if target != group[0]:
            record["same_frame_as"] = str(group[0])
        records.append((target, data, record))
    return data, digest, records


@tool(
    description="用 Playwright 做交互验收：点击、悬停、填写表单、按键、滚动与等待，返回 URL、标题、"
                "scrollY/scrollHeight、指定 selector 数量、最终截图。page_errors 记录导航或动作期间的未捕获页面异常，"
                "截图成功时也要检查这些异常。可测量并截图记录一次动效。",
    params={
        "url": "网页地址。与 path 二选一。",
        "path": "工作树内 HTML 入口（如 index.html），离线加载同目录脚本、样式与图片，支持点击，无需预览端口。",
        "output": "可省略。默认把操作完成后的截图保存到本树 .screenshots/，返回图片和实际路径。",
        "checkpoints": checkpoint_spec(),
        "actions": "动作数组：[{type:'click'|'hover',selector:'...',wait_ms?},"
                   "{type:'fill',selector:'...',value:'文本或下拉选项的值'},{type:'type',selector:'...',text:'追加文本'},"
                   "{type:'press',key:'Escape',selector?},{type:'scroll',y:2000,wait_ms?},{type:'wait',ms:500},"
                   "{type:'reload'},{type:'goto',url:'/同源路径'}]。"
                   "press 未指定 selector 时作用于网页当前焦点。动作参数会进入运行记录，表单只填测试数据。",
        "selectors": "可选 selector 数组，返回每个 selector 的匹配数量（例如 '.cmp-video-card'）",
        "width": "视口宽度，默认 1920",
        "height": "视口高度，默认 1080",
        "reduced_motion": "可选 reduce 或 no-preference。进入页面前模拟系统动效偏好，返回实际媒体匹配及所选唯一元素的计算样式。",
        "settle_ms": "导航到 DOM 就绪后等待的毫秒数，默认 800。测初始加载态可传 0；页面必须实际呈现该状态。",
        "motion": "可选动效场景：{id,selector,trigger:{type:'click'|'hover',selector},sample_ms:[0,120],"
                  "settled_ms:400,assertions:[{at:'before'|'after'|120|'throughout',property,min?,max?,equals?}],"
                  "crop_selector?}。数值属性 x/y/width/height/opacity/border_width（四边最大值）/"
                  "border_top_width/border_right_width/border_bottom_width/border_left_width/outline_width 使用"
                  " min/max 或数值 equals（如 opacity equals 0.5）；box_shadow、border_{top,right,bottom,left}_{color,style}、outline_color、outline_style"
                  "使用 equals 比较浏览器计算后的字符串（如 'rgb(29, 43, 64)' 或 'solid'）；focus_visible 使用布尔"
                  " equals。throughout 检查本次触发后的"
                  "浏览器动画帧到稳定为止，完整逐帧记录只写 motion.json。capture_issues 记录未在时窗内"
                  "取得的过程截图，此时 passed=false。保留拼图、原帧与逐项判定。",
    },
)
def page_interact(url: str = "", actions: list[dict] | None = None, selectors: list[str] | None = None,
                  width: int = 1920, height: int = 1080, motion: dict | None = None,
                  reduced_motion: str | None = None, settle_ms: int = 800, path: str = "", output: str = "",
                  checkpoints: str | list[str] | dict | None = None) -> str:
    if bool(url) == bool(path):
        return "错误：url 与 path 须指定其中一项。"
    if url and (problem := _check_url(url)):
        return problem
    if motion is not None and (not isinstance(motion, dict) or not motion):
        return "错误：motion 需要非空动效场景。"
    if output and (not isinstance(output, str) or Path(output).suffix.lower() != ".png"
                   or "@@" in output or any(ord(ch) < 32 for ch in output)):
        return "错误：普通交互截图的 output 只接受 PNG 路径。"
    if actions is None:
        actions = []
    if reduced_motion is not None and reduced_motion not in REDUCED_MOTION_PREFERENCES:
        return "错误：reduced_motion 需要 reduce 或 no-preference"
    if type(settle_ms) is not int or not 0 <= settle_ms <= 30000:
        return "错误：settle_ms 需要 0 至 30000 的整数毫秒数"
    if not isinstance(actions, list):
        return "错误：actions 需要动作数组。只看页面可省略。"
    try:
        actions = _prepare_actions(actions)
        final = image_output("interact", output=output, screenshots_only=checkpoints is not None) if output else None
        targets = _checkpoint_targets(checkpoints, actions, final, motion)
        # Numbered action captures precede a motion trigger. Named final states follow it.
        last = targets.pop("final" if motion is not None else len(actions), [])
        if any(final in group for group in targets.values()):
            # Preserve the named evidence and keep the last frame in the same owner's directory.
            final = final.with_name(image_output("interact-final", screenshots_only=True).name)
    except (OSError, ValueError, RuntimeError) as exc:
        return f"错误：{exc}"
    stage = "browser"
    page_errors = []
    error_count = 0
    session = active_browser()
    private_values = session.private if session else set()

    def public_text(value: str) -> str:
        for secret in sorted(private_values, key=len, reverse=True):
            value = value.replace(secret, "«redacted»")
        return redact_secrets(value)

    def on_page_error(error):
        nonlocal error_count
        error_count += 1
        if len(page_errors) < 8:
            page_errors.append({"stage": stage, "message": public_text(str(error))[:400]})

    try:
        viewport = {"width": int(width), "height": int(height)}
        stage = "navigation"
        rendered = {} if path else None
        if session:
            rendered = session.rendered if path else None
            for error in session.errors:
                on_page_error(error)
            session.listener = on_page_error
        context = (nullcontext(session.page) if session else
                   _interactive_page(url, path, viewport, on_page_error, reduced_motion, rendered))
        with context as page:
            if settle_ms:
                page.wait_for_timeout(settle_ms)
            frames = []
            for index in range(len(actions) + 1):
                check_cancelled()
                if index:
                    stage = f"actions[{index - 1}]"
                    perform_step(page, actions[index - 1], private_values, session)
                if group := targets.get(index):
                    stage = f"checkpoints[{index}]"
                    observed = _observe(page, selectors, reduced_motion, public_text)
                    _, _, records = _capture(page, group, observed, index, error_count)
                    frames.extend(records)
            stage = "motion" if motion is not None else "capture"
            captured = capture_motion(page, motion, image_output("motion", suffix="capture")) if motion is not None else None
            info = _observe(page, selectors, reduced_motion, public_text)
            target = final or (last[0] if last else image_output("interact"))
            data, digest, records = _capture(page, last, info, len(actions), error_count)
            frames.extend(records)
            if target not in last:
                write_atomic_bytes(target, data)
            info.update(screenshot=str(target), sha256=digest, page_errors=page_errors, page_error_count=error_count)
            if frames:
                for path_to_save, image_bytes, _ in frames:
                    write_atomic_bytes(path_to_save, image_bytes)
                info["checkpoints"] = [record for _, _, record in frames]
            if captured is not None:
                info["motion"] = captured
            if rendered is not None:
                info["rendered"] = rendered
            files = [file for file, _, _ in frames]
            if (session or frames or final) and target not in files:
                files.append(target)
            lines = [json.dumps(info, ensure_ascii=False), *(image_result(target) for target in files)]
            if captured is not None:
                lines.append(f"@@IMAGE:{captured['montage']}@@")
            return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001
        observed = f"；已观察到页面异常：{json.dumps(page_errors, ensure_ascii=False)}" if page_errors else ""
        return f"错误：交互验收失败（{stage}）：{type(exc).__name__}: {public_text(str(exc))}{observed}"
    finally:
        if session:
            session.listener = None
