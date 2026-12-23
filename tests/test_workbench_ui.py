"""The desktop and HTTP service must show the same external workbench build."""
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from forchat import ui_assets
from forchat.providers import FakeProvider
from forchat.server import RunManager, _make_handler


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCHAT_SERVER_TOKEN", raising=False)
    monkeypatch.delenv("FORCHAT_UI_ROOT", raising=False)
    monkeypatch.setattr(ui_assets, "WORKBENCH", tmp_path / "workbench")
    manager = RunManager(tmp_path / ".runs", Path(__file__).resolve().parents[1] / "examples/workflows",
                         lambda: FakeProvider([]))
    handler = _make_handler(manager)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(5)
            handler.stop_triggers()


def test_external_build_paths_and_deep_links(service, tmp_path, monkeypatch):
    root = tmp_path / "workbench/dist-forchat"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text('<script src="./assets/main.js"></script>', encoding="utf-8")
    (root / "assets/main.js").write_bytes(b"document.title='workbench'")
    (root / "workbench.html").write_bytes(b"offline demo")
    with pytest.raises(HTTPError) as error:
        urlopen(service + "/ui/workbench.html", timeout=5)
    assert error.value.code == 404
    with urlopen(service + "/ui?project=p-1&workflow=flow", timeout=5) as response:
        assert response.url == service + "/ui/?project=p-1&workflow=flow"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.read() == (root / "index.html").read_bytes()
    with urlopen(service + "/ui/assets/main.js", timeout=5) as response:
        assert response.read() == (root / "assets/main.js").read_bytes()
    packaged = tmp_path / "sidecar/ui"
    packaged.mkdir(parents=True)
    (packaged / "index.html").write_bytes(b"packaged")
    monkeypatch.setenv("FORCHAT_UI_ROOT", str(packaged))
    with urlopen(service + "/ui/", timeout=5) as response:
        assert response.read() == b"packaged"


def test_missing_workbench_has_no_legacy_fallback(service, tmp_path):
    (tmp_path / "workbench/dist").mkdir(parents=True)
    (tmp_path / "workbench/dist/index.html").write_bytes(b"demo must never load")
    (tmp_path / "workbench/private").write_bytes(b"not in dist")
    for path in ("/ui/", "/ui/%2e%2e/private", "/ui/..%5cprivate", "/ui/%00", "/ui/missing.js",
                 "/app", "/app.css", "/app.js", "/run.css"):
        with pytest.raises(HTTPError) as error:
            urlopen(service + path, timeout=5)
        assert error.value.code == 404, path
    with urlopen(service + "/health", timeout=5) as response:
        assert response.status == 200


def test_static_page_load_does_not_exhaust_run_monitor_or_controls(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_UI_ROOT",str(tmp_path/"ui"))
    (tmp_path/"ui").mkdir()
    (tmp_path/"ui/index.html").write_bytes(b"ui")
    manager = RunManager(tmp_path / ".runs", Path(__file__).resolve().parents[1] / "examples/workflows",
                         lambda: FakeProvider([]), rate_limit_per_min=2)
    handler = _make_handler(manager)
    with ThreadingHTTPServer(("127.0.0.1",0),handler) as server:
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        url=f"http://127.0.0.1:{server.server_port}"
        try:
            for endpoint in ("/ui/","/ui/","/workspace","/workspace"):
                with urlopen(url+endpoint,timeout=5) as response:
                    assert response.status==200
            with pytest.raises(HTTPError) as err:
                urlopen(url+"/workspace",timeout=5)
            assert err.value.code==429
            from urllib.request import Request
            with urlopen(Request(url+"/sessions",data=b'{"title":"untitled"}'),timeout=5) as response:
                assert response.status==201
        finally:
            server.shutdown()
            handler.stop_triggers()
            thread.join(5)
