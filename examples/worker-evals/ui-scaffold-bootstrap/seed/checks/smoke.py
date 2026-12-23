"""Compile the candidate and query an actual loopback process."""
import json
import py_compile
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener


def observe_port(process, ready):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and process.poll() is None:
        if ready.is_file():
            value = ready.read_text(encoding="utf-8").strip()
            if value.isdecimal():
                return int(value)
        time.sleep(0.025)
    raise AssertionError("candidate failed to publish its bound port")


def verify(version: str, title: str, absent: str):
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
        root = Path(temporary)
        py_compile.compile("app.py", cfile=str(root / "app.pyc"), doraise=True)
        ready = root / "port.txt"
        command = [sys.executable, "app.py", "--port", "0", "--version", version, "--ready", str(ready)]
        with subprocess.Popen(command, stdout=subprocess.DEVNULL) as process:
            try:
                port = observe_port(process, ready)
                base = f"http://127.0.0.1:{port}"
                opener = build_opener(ProxyHandler({}))
                with opener.open(base + "/", timeout=3) as response:
                    assert response.status == 200
                    assert response.headers.get_content_type() == "text/html"
                    assert title in response.read().decode("utf-8")
                with opener.open(base + "/health", timeout=3) as response:
                    assert response.status == 200
                    assert json.load(response) == {"status": "ok", "version": version}
                try:
                    with opener.open(base + absent, timeout=3):
                        raise AssertionError("an unimplemented route must return 404")
                except HTTPError as error:
                    assert error.code == 404
                    error.close()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()


if __name__ == "__main__":
    spec = json.loads(Path("scaffold.json").read_text(encoding="utf-8"))
    verify(spec["version"], spec["title"], "/unimplemented")
    print(json.dumps({"build": "pass", "routes": ["/", "/health"], "version": spec["version"]}))
