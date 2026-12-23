"""Require the main-document receipt before inspecting this exact browser page."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from ..atomic_file import ordinary_project_file
from ..check_specs import relative_check_path
from ..isolation import workspace
from ..preview_assets import asset_mime, preview_asset
from ..workspace_scan import protected_path_problem

strict = ContextVar("forchat_verify_browser_candidate", default=False)
FROZEN_CANDIDATE_HOST = "candidate.invalid"
_STATIC_PREVIEW_HOST = "preview.invalid"


def route_assets(context, host, read_asset):
    """Serve workspace artifacts inside a browser context without a network listener."""
    def serve(route):
        parts = urlsplit(route.request.url)
        if parts.scheme != "https" or parts.netloc != host:
            return route.abort()
        name = unquote(parts.path).lstrip("/") or "index.html"
        try:
            data = read_asset(name)
            if data is None:
                raise ValueError("missing asset")
        except (OSError, RuntimeError, ValueError):
            return route.fulfill(status=404, body="missing asset")
        return route.fulfill(body=data, content_type=asset_mime(name))

    context.route("**/*", serve)


@contextmanager
def static_preview(path, *, viewport=None, hide_scrollbars=False, interactive=False, on_error=None, reduced_motion=None,
                   rendered=None):
    """Render an authorized static HTML file and its colocated assets offline."""
    from playwright.sync_api import sync_playwright

    from .page_layout import _launch

    root = workspace().resolve()
    raw = Path(path)
    target = raw if raw.is_absolute() else root / raw
    relative = target.relative_to(root).as_posix() if target.is_relative_to(root) else ""
    try:
        valid = (relative_check_path(relative) and ":" not in relative and not protected_path_problem(target)
                 and target.suffix.lower() in {".html", ".htm"} and ordinary_project_file(root, Path(relative)))
    except FileNotFoundError:
        raise ValueError(f"当前工作树缺少预览入口 {relative}。先核对候选中的 HTML 路径。"
                         "若页面需要生成，请在本树运行生成命令。整合时由负责人在 delivery_commands 的 outputs "
                         "中列出入口和资源，由主控在合并后生成并交给独验。") from None
    if not valid:
        raise ValueError("离线预览须指定工作区内的普通 HTML 文件。参考图片请用 read_image。")

    if rendered is not None:
        rendered.update(entry=relative, files={}, complete=True)

    def read_asset(name):
        try:
            data = preview_asset(target.parent, name, scripted=interactive)
        except (OSError, RuntimeError, ValueError):
            if rendered is not None:
                rendered["complete"] = False
            raise
        if rendered is not None:
            if data is None:
                rendered["complete"] = False
            else:
                # Hash exactly what the browser received, not a later reread.
                key = (target.parent/name).relative_to(root).as_posix()
                digest = sha256(data).hexdigest()
                if rendered["files"].setdefault(key, digest) != digest:
                    rendered["complete"] = False
        return data

    with sync_playwright() as pw:
        browser = _launch(pw, hide_scrollbars=hide_scrollbars)
        try:
            context = browser.new_context(viewport=viewport, java_script_enabled=interactive, offline=True,
                                          service_workers="block", accept_downloads=False)
            route_assets(context, _STATIC_PREVIEW_HOST, read_asset)
            page = context.new_page()
            if on_error:
                page.on("pageerror", on_error)
            if reduced_motion is not None:
                page.emulate_media(reduced_motion=reduced_motion)
            address = f"https://{_STATIC_PREVIEW_HOST}/{quote(target.name, safe='')}"
            response = page.goto(address, wait_until="load", timeout=10000)
            if response is None or not response.ok or page.url != address:
                raise ValueError("静态 HTML 主文档未成功加载。")
            yield page
        finally:
            browser.close()


@contextmanager
def candidate_evidence():
    token = strict.set(True)
    try:
        yield
    finally:
        strict.reset(token)


def navigate(page, url, **options):
    if not strict.get():
        return page.goto(url, **options)
    requested = page.evaluate("url => new URL(url).href", url)
    try:
        response = page.goto(url, **options)
    except Exception as exc:
        detail = str(exc).partition("\n")[0]
        if "ERR_CONNECTION_REFUSED" in detail:
            detail += "。使用已确认启动的预览地址；静态 HTML 可直接传 path。"
        raise ValueError(f"候选未就绪，尚未取证：{detail}") from exc
    if response is None or not response.ok or page.url != requested:
        status = response.status if response is not None else "无主文档回执"
        raise ValueError(f"候选未就绪，尚未取证：HTTP {status}，最终 URL {page.url}，预期 {requested}")
    return response


def document(url, *, text=False):
    from playwright.sync_api import sync_playwright

    from .page_layout import _launch

    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            page = browser.new_page()
            navigate(page, url, wait_until="domcontentloaded", timeout=15000)
            return page.locator("body").inner_text() if text else page.content()
        finally:
            browser.close()
