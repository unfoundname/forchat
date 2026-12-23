"""Load the built site in a real browser from immutable local assets, without a listening process."""
import hashlib

from .atomic_file import read_regular_file
from .frontend_candidate import project_path
from .tools._candidate_browser import (
    FROZEN_CANDIDATE_HOST,
    candidate_evidence,
    navigate,
    route_assets,
)
from .tools.page_interact import _perform_action, _prepare_actions
from .tools.page_layout import _launch

ORIGIN = f"https://{FROZEN_CANDIDATE_HOST}"
_ROUTE_CHANGED = "补充取证已离开冻结路由，请由统筹复验跨页操作。"
_PRESS_SETTLE_MS = 160


def prepare_case_step(step, *, observation=False):
    kind = step.get("type")
    if kind == "evaluate":
        if not isinstance(step.get("js"), str) or not step["js"].strip():
            raise ValueError("evaluate 需要非空 js 表达式。")
        if "assert" in step and type(step["assert"]) is not bool:
            raise ValueError("evaluate.assert 须为布尔值。")
    elif kind == "reload":
        if "ready" in step and (not isinstance(step["ready"], str) or not step["ready"].strip()):
            raise ValueError("reload.ready 须为非空选择器。")
    elif kind == "back" or observation and kind == "observe_selectors":
        pass
    else:
        if kind == "wait" and ("selector" in step or "timeout" in step or "timeout_ms" in step):
            raise ValueError("wait 仅支持按 ms 等待；选择器应由就绪条件或后续交互检查。")
        return _prepare_actions([step])[0]
    return step


def _observe_selectors(page, step):
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    results = {}
    bounds = step.get("bounds")
    properties = step.get("computed_styles", [])
    for selector in step["selectors"]:
        locator = page.locator(selector)
        count = locator.count()
        if not bounds and not properties:
            results[selector] = count
            continue
        sample = {"count": count}
        if bounds:
            sample["box"] = None
        if properties:
            sample["computed_styles"] = None
        if count:
            try:
                if bounds:
                    sample["box"] = locator.first.bounding_box(timeout=1000)
                if properties:
                    sample["computed_styles"] = locator.first.evaluate("""(element, names) => {
                        const css = getComputedStyle(element);
                        return Object.fromEntries(names.map(name => [name, css.getPropertyValue(name)]));
                    }""", properties, timeout=1000)
            except PlaywrightTimeoutError:
                pass  # The element may disappear between counting and measuring.
        results[selector] = sample
    return results


def _start_pointer_observation(page, selector, bound_url):
    target = page.locator(selector)
    if target.count() != 1:
        raise ValueError("probe.pointer_down 须唯一匹配一个可见控件。")
    target.hover(timeout=2000)
    if page.url != bound_url:
        raise ValueError(_ROUTE_CHANGED)
    target.evaluate("""element => {
        const evidence = {trusted_down: false, pointer_up_seen: false, click_seen: false,
                          trusted_up: false, trusted_click: false};
        let pointerId = null;
        window.__forchatFrozenPointerObservation = evidence;
        addEventListener('pointerdown', event => {
            evidence.trusted_down = event.isTrusted && event.pointerType === 'mouse' && event.button === 0 &&
                event.composedPath().includes(element);
            if (evidence.trusted_down) pointerId = event.pointerId;
        }, {capture: true, once: true});
        addEventListener('pointerup', event => {
            evidence.pointer_up_seen = true;
            evidence.trusted_up = event.isTrusted && event.pointerId === pointerId && event.button === 0 &&
                event.composedPath().includes(element);
        }, {capture: true, once: true});
        addEventListener('click', event => {
            evidence.click_seen = true;
            if (event.isTrusted && event.button === 0 && event.composedPath().includes(element)) {
                evidence.trusted_click = true;
            }
        }, {capture: true});
    }""", timeout=1000)
    page.mouse.down(button="left")
    page.wait_for_timeout(_PRESS_SETTLE_MS)


def _pointer_evidence(page, bound_url, *, released=False):
    if page.url != bound_url:
        raise ValueError(_ROUTE_CHANGED)
    evidence = page.evaluate("() => window.__forchatFrozenPointerObservation || null")
    if released:
        if not evidence or not evidence["trusted_down"] or not evidence["trusted_up"]:
            raise ValueError("没有观察到同一控件的可信鼠标按住和释放。")
    elif not evidence or not evidence["trusted_down"] or evidence["pointer_up_seen"] or evidence["click_seen"]:
        raise ValueError("未取得持续按住的可信事件，或观察期间发生释放或点击。")
    return evidence


def verify_pages(dist, cases, output, rows, *, keep_route=False, init_scripts=None):
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    def read_asset(name):
        return read_regular_file(project_path(dist, name), 64 * 1024 * 1024)

    with sync_playwright() as pw, candidate_evidence():
        browser = _launch(pw)
        try:
            for index,case in enumerate(cases):
                errors = []
                boot_errors = []
                width,height = case.get("viewport",[1280,800])
                ctx = browser.new_context(viewport={"width":width,"height":height},service_workers="block",
                                          accept_downloads=False)
                row = {"id":case["id"],"expected":case["expected"],"viewport":[width,height],"steps":[],"passed":False}
                rows.append(row)
                page = None
                address = ORIGIN + "/?" + case.get("query", "") + case.get("route", "")
                bound_url = None
                pointer_target = None
                pointer_released = False
                try:
                    route_assets(ctx, FROZEN_CANDIDATE_HOST, read_asset)
                    ctx.route_web_socket("**/*", lambda ws: ws.close())
                    if "init_script" in case:
                        fixture = (init_scripts or {}).get(case["id"])
                        if fixture is None or fixture.sha256 != case["init_script"]["sha256"]:
                            raise ValueError("没有与冻结用例匹配的已核对初始化脚本")
                        try:
                            ctx.add_init_script(script=fixture.source)
                        except PlaywrightError:
                            raise ValueError("浏览器无法加载已核对的初始化脚本") from None
                        row["init_script_sha256"] = fixture.sha256
                    page = ctx.new_page()
                    preference = case.get("reduced_motion") if keep_route else None
                    if preference is not None:
                        page.emulate_media(reduced_motion=preference)
                    page.on("pageerror",lambda error: errors.append(str(error)))
                    page.set_default_timeout(4000)
                    page.add_init_script("""new MutationObserver(() => {
                        if (document.querySelector('#boot-error[data-active="1"]')) window.__forchatBootError=true
                    }).observe(document,{subtree:true,childList:true,attributes:true})""")
                    navigate(page, address, wait_until="load", timeout=15000)
                    bound_url = page.url
                    page.wait_for_selector(case["ready"],timeout=5000)
                    if preference is not None:
                        matches = page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
                        row["reduced_motion"] = {"requested": preference, "matches_reduce": matches}
                        if matches is not (preference == "reduce"):
                            raise ValueError("浏览器的实际动效偏好未匹配本次请求。")
                    for step_number, step in enumerate(case["steps"], start=1):
                        if keep_route and page.url != bound_url:
                            raise ValueError(_ROUTE_CHANGED)
                        step = prepare_case_step(step, observation=keep_route)
                        kind = step["type"]
                        log = {"type":kind,"label":step.get("label") or step.get("selector") or kind}
                        row["steps"].append(log)
                        if kind=="back":
                            page.go_back(wait_until="domcontentloaded",timeout=5000)
                        elif kind=="reload":
                            page.reload(wait_until="domcontentloaded",timeout=5000)
                            page.wait_for_selector(step.get("ready") or case["ready"],timeout=5000)
                        elif keep_route and kind == "observe_selectors":
                            pointer_target = step.get("pointer_down")
                            if pointer_target:
                                if step_number != len(case["steps"]):
                                    raise ValueError("鼠标按住观测须为最后一步。")
                                _start_pointer_observation(page, pointer_target, bound_url)
                                _pointer_evidence(page, bound_url)
                            log["value"] = _observe_selectors(page, step)
                            if pointer_target:
                                log["pointer_down"] = {"selector": pointer_target, "settle_ms": _PRESS_SETTLE_MS,
                                                       **_pointer_evidence(page, bound_url)}
                                if step.get("pointer_release"):
                                    page.mouse.up(button="left")
                                    pointer_released = True
                                    page.wait_for_timeout(_PRESS_SETTLE_MS)
                                    log["pointer_release"] = {
                                        "selector": pointer_target, "settle_ms": _PRESS_SETTLE_MS,
                                        **_pointer_evidence(page, bound_url, released=True),
                                        "value": _observe_selectors(page, step),
                                    }
                        elif kind=="evaluate":
                            log["value"] = page.evaluate(step["js"])
                            if step.get("assert") and log["value"] is not True:
                                row["failure_kind"] = "assertion"
                                raise ValueError(f"{log['label']}：{log['value']}")
                        else:
                            _perform_action(page, step, set())
                        if keep_route and page.url != bound_url:
                            raise ValueError(_ROUTE_CHANGED)
                        if page.evaluate("Boolean(window.__forchatBootError)") and case["id"] not in boot_errors:
                            boot_errors.append(case["id"])
                    if case.get("check_page_errors", True):
                        row["runtime"] = {"uncaught":errors.copy(),"boot_error_cases":boot_errors.copy(),
                                          "legacy_bundle_flag":page.evaluate("window.__SM_BUNDLE_LOADED__ ?? null"),
                                          "entry":page.url, "title":page.title()}
                        if errors or boot_errors:
                            raise ValueError(str(row["runtime"]))
                    row["passed"] = True
                except Exception as exc:
                    row["actual"] = str(exc)[:1800]
                    row["definition"] = case
                finally:
                    try:
                        if page and keep_route and page.url != bound_url:
                            if row["passed"]:
                                row.update(passed=False, actual="截图前已离开冻结路由。")
                        elif page:
                            filename = f"{index+1:02}.png"
                            image_path = output / filename
                            if pointer_target:
                                _pointer_evidence(page, bound_url, released=pointer_released)
                            pixels = page.screenshot(path=image_path,timeout=10000)
                            try:
                                if keep_route and page.url != bound_url:
                                    raise ValueError("截图期间已离开冻结路由。")
                                if pointer_target:
                                    _pointer_evidence(page, bound_url, released=pointer_released)
                                    row["screenshot_state"] = "pointer_release" if pointer_released else "pointer_down"
                            except ValueError:
                                image_path.unlink(missing_ok=True)
                                raise
                            row.update(screenshot=filename,image_sha256=hashlib.sha256(pixels).hexdigest())
                    except Exception as exc:
                        row.update(passed=False,screenshot_error=str(exc))
                    finally:
                        ctx.close()
        finally:
            browser.close()
