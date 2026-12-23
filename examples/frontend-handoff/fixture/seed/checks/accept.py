"""Build the candidate, serve it on loopback, and exercise the interface."""
import json
import subprocess
import threading
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def serve_candidate(dist, items, error):
    release = threading.Event()
    requests = []

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/api/queue":
                return super().do_GET()
            requests.append(self.path)
            if len(requests) == 1:
                release.wait(5)
                status, payload = error, {"error": "host fixture"}
            else:
                status, payload = 200, {"items": items}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    bound_handler = partial(Handler, directory=str(dist))
    with ThreadingHTTPServer(("127.0.0.1", 0), bound_handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/", release, requests
        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=3)


def rgb(value):
    return "rgb(" + ", ".join(str(int(value[index:index+2], 16)) for index in (1, 3, 5)) + ")"


def verify_view(browser, dist, spec, width, items, error):
    from playwright.sync_api import expect

    page = browser.new_page(viewport={"width": width, "height": 600})
    try:
        with serve_candidate(dist, items, error) as (base, release, requests):
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base)
                       else route.abort())
            page.goto(base, wait_until="domcontentloaded")
            filters, labels = spec["components"]["filters"], spec["components"]["results"]
            results, apply = page.locator("#results"), page.locator("#apply-filter")
            badge = labels.get("status_badge")
            observed_states = []

            def expect_state(state):
                expect(results.get_by_text(labels[state], exact=True)).to_be_visible(timeout=3000)
                if badge is None:
                    return
                target = results.locator(f"#{badge['id']}")
                expect(target).to_be_visible(timeout=2000)
                expect(target).to_have_text(labels[state], timeout=2000)
                expect(target).to_have_attribute("data-state", state, timeout=2000)
                assert target.get_attribute("style") is None, "status badge styles must come from the stylesheet"
                actual = target.evaluate("e => [getComputedStyle(e).backgroundColor, getComputedStyle(e).borderTopLeftRadius]")
                assert actual == [rgb(badge["background_by_state"][state]), f"{badge['radius_px']}px"], actual
                observed_states.append(state)

            expect_state("loading")
            expect(apply).to_be_disabled(timeout=2000)
            assert apply.evaluate("(e) => getComputedStyle(e).opacity") == str(filters["disabled_opacity"])
            release.set()
            expect_state("error")
            assert len(requests) == 1, "the original error must remain visible until user retries"
            page.keyboard.press("Tab")
            expect(apply).to_be_focused(timeout=2000)
            outline = apply.evaluate("(e) => [getComputedStyle(e).outlineWidth, getComputedStyle(e).outlineColor]")
            tokens = spec["tokens"]
            assert outline == [f"{filters['focus_outline_px']}px", rgb(tokens["accent"])], outline
            page.locator("#retry").click()
            status = "ready" if items else "empty"
            expect_state(status)
            if items:
                expect(results.get_by_text(items[0]["label"], exact=True)).to_be_visible(timeout=3000)
            expect(results.get_by_text(labels["error"], exact=True)).to_have_count(0)
            assert len(requests) == 2, "one click must make exactly one new request"
            if badge is not None:
                apply.click()
                page.wait_for_function("!document.querySelector('#apply-filter').disabled")
                expect_state(status)
                assert len(requests) == 3, "the filter button must continue to submit exactly one request"
            view = page.locator(".board").evaluate("""element => {
                const style = getComputedStyle(element);
                const panel = getComputedStyle(element.querySelector('#results'));
                const body = getComputedStyle(document.body);
                return {
                    order: Array.from(element.children).map(child => child.id),
                    columns: style.gridTemplateColumns.split(' ').length, gap: style.gap,
                    overflow: document.documentElement.scrollWidth > innerWidth,
                    surface: panel.backgroundColor, radius: panel.borderTopLeftRadius,
                    background: body.backgroundColor, text: body.color, font: body.fontFamily.split(',')[0],
                };
            }""")
            layout = spec["layout"]
            columns = layout["mobile_columns" if width < layout["desktop_min_width_px"] else "desktop_columns"]
            assert view == {
                "order": layout["sections"], "columns": columns, "gap": f"{tokens['gap_px']}px",
                "overflow": False, "surface": rgb(tokens["surface"]), "radius": f"{tokens['radius_px']}px",
                "background": rgb(tokens["background"]), "text": rgb(tokens["text"]), "font": tokens["font_family"],
            }, view
            return {"width": width, "requests": len(requests), "recovered": "records" if items else "empty",
                    "outline": outline, **view, **({"status_states": observed_states} if badge is not None else {})}
    finally:
        page.close()


def verify(*, widths, label, error):
    from playwright.sync_api import Error, sync_playwright

    spec = json.loads(Path("design-handoff.json").read_text(encoding="utf-8"))
    assert spec["schema_version"] == 1
    with TemporaryDirectory(prefix="queue-handoff-") as tmp:
        dist = Path(tmp) / "dist"
        build = subprocess.run(["node", "checks/build.mjs", str(dist)], timeout=18, capture_output=True,
                               encoding="utf-8", errors="replace")
        assert build.returncode == 0, build.stdout + build.stderr
        with sync_playwright() as api:
            try:
                browser = api.chromium.launch(channel="msedge", headless=True)
            except Error:
                browser = api.chromium.launch(headless=True)
            try:
                views = [
                    verify_view(browser, dist, spec, width, [{"id": "q-independent", "label": label}] if i else [],
                                error)
                    for i, width in enumerate(widths)
                ]
            finally:
                browser.close()
    print(json.dumps({"build": "pass", "browser": views}, ensure_ascii=False))


if __name__ == "__main__":
    verify(widths=(375, 1024), label="队列条目 4832", error=503)
