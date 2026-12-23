"""A read-only, disposable browser origin for a published static project."""
from __future__ import annotations

import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import unquote, urlsplit

from .atomic_file import ordinary_project_file
from .input_snapshot import freeze_input_tree
from .preview_assets import asset_mime, preview_asset
from .ui_assets import ui_root

_INSPECTOR = ".forchat-element-probe.js"
_PROLOG = re.compile(rb"^(?:\xef\xbb\xbf)?(?:\s*<!doctype\b[^>]*>)?", re.I)


def _inspector():
    path = ui_root() / "assets" / "element-probe.js"
    try:
        if path.is_file() and path.resolve() == path and path.stat().st_size <= 128*1024:
            return path.read_bytes() + b".connectPreview();"
    except OSError:
        pass
    return None


def static_entry(snapshot: Path | None) -> Path | None:
    if snapshot is not None:
        for entry in ("dist/index.html", "build/index.html", "index.html"):
            try:
                target = ordinary_project_file(snapshot, Path(entry))
            except (OSError, RuntimeError):
                continue
            if target:
                return target
    return None


def _handler(directory, prefix, inspector):
    class Document(BaseHTTPRequestHandler):
        server: ThreadingHTTPServer

        def log_message(self, *args):
            pass

        def do_GET(self):
            origin = f"127.0.0.1:{self.server.server_port}"
            try:
                path = urlsplit(self.path).path
                if self.headers.get("Host") != origin or not path.startswith(prefix):
                    raise ValueError("not a preview path")
                name = unquote(path[len(prefix):], errors="strict") or "index.html"
                data = inspector if name == _INSPECTOR else preview_asset(directory, name, scripted=True)
                if data is None:
                    raise ValueError("missing")
                # Only modify the browser's disposable response. Downloads, assets, and the
                # verified snapshot stay byte-for-byte identical. Keep the opaque sandbox.
                if (inspector and name.lower().endswith((".htm", ".html"))
                        and self.headers.get("Sec-Fetch-Dest") == "iframe"):
                    match = _PROLOG.match(data)
                    offset = match.end() if match else 0
                    script = f'<script src="{prefix}{_INSPECTOR}" charset="utf-8"></script>'.encode("ascii")
                    data = data[:offset] + script + data[offset:]
            except (OSError, RuntimeError, ValueError):
                self.send_error(404)
                return
            url = "http://" + origin + prefix
            self.send_response(200)
            self.send_header("Content-Type", asset_mime(name))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Access-Control-Allow-Origin","null")
            self.send_header("Content-Security-Policy",
                             f"sandbox allow-scripts; default-src 'none'; base-uri 'none'; form-action 'none'; "
                             f"script-src {url} 'unsafe-inline'; style-src {url} 'unsafe-inline'; "
                             f"img-src {url} data: blob:; font-src {url} data:; connect-src {url}; "
                             "frame-ancestors http://127.0.0.1:* http://localhost:*")
            self.end_headers()
            self.wfile.write(data)
    return Document


class StaticPreview:
    def __init__(self, source, version):
        self.temporary = TemporaryDirectory(prefix="fc-static-")
        self.disposed = False
        try:
            workspace = Path(self.temporary.name).resolve() / "site"
            freeze_input_tree(source, workspace, expected=version["accepted_sha256"])
            entry = static_entry(workspace)
            if not entry:
                raise ValueError("已验快照中没有可预览的 HTML 入口")
            prefix = "/" + secrets.token_urlsafe(24) + "/"
            inspector = _inspector()
            self.inspectable = bool(inspector)
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(entry.parent, prefix, inspector))
            self.url = f"http://127.0.0.1:{self.server.server_port}{prefix}"
            self.thread = Thread(target=self.server.serve_forever, args=(0.1,), daemon=True)
            self.thread.start()
        except BaseException:
            if hasattr(self, "server"):
                self.server.server_close()
            self.temporary.cleanup()
            raise

    def describe(self):
        return {"status":"stopped" if self.disposed else "ready", "url":None if self.disposed else self.url,
                "log":"", "error":None, "inspectable": self.inspectable and not self.disposed}

    def close(self):
        if not self.disposed:
            if self.thread.is_alive():
                self.server.shutdown()
            self.server.server_close()
            self.thread.join(3)
            self.temporary.cleanup()
            self.disposed = True
