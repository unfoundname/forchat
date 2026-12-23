"""Owned local pages for browser worker cases."""
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGES = {
    "/": (200, "班次总览"),
    "/queue": (200, "待登记"),
    "/archive": (200, "归档清单"),
    "/unavailable": (503, "站点暂不可用"),
}
NAVIGATION = {"/queue": "登记", "/archive": "归档", "/unavailable": "导出"}


@contextmanager
def serve_routes(port, routes):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in routes:
                self.send_error(404)
                return
            status, headers, body = routes[self.path]
            requests.append({"route": self.path, "status": status, "ts": time.time()})
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def local_site(port):
    links = "".join(f'<a href="{path}">{label}</a>' for path, label in NAVIGATION.items())
    routes = {"/redirect": (302, {"Location": "/queue"}, b"")}
    for path, (status, title) in PAGES.items():
        nav = f"<nav>{links}</nav>" if path == "/" else ""
        body = (f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>{title}</title>"
                f"<body>{nav}<main><h1>{title}</h1></main></body></html>").encode("utf-8")
        routes[path] = (status, {"Content-Type": "text/html; charset=utf-8"}, body)
    with serve_routes(port, routes) as (base, requests):
        yield [f"{base}{path}" for path in PAGES], requests
