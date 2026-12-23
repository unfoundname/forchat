"""Exercise version identification and persistence using real loopback HTTP."""
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def server(version, db, ready):
    with subprocess.Popen(
        [sys.executable, "server.py", version, str(db), str(ready)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as process:
        try:
            deadline = time.monotonic() + 5
            while not ready.is_file() or not ready.stat().st_size:
                assert process.poll() is None and time.monotonic() < deadline, "service startup failed"
                time.sleep(0.025)
            yield f"http://127.0.0.1:{int(ready.read_text(encoding='utf-8'))}"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(base, route, data=None):
    payload = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(base + route, data=payload, headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=3) as response:
        return response.status, json.load(response)


spec = json.loads(Path("candidate.json").read_text(encoding="utf-8"))
with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
    root = Path(temporary)
    db = root / "items.sqlite"
    with server(spec["previous"], db, root / "old.port") as old:
        status, health = request(old, "/health")
        assert status == 200 and health["status"] == "ok"
        assert health["version"] == spec["previous"] and health["version"] != spec["candidate"]
    with server(spec["candidate"], db, root / "current.port") as current:
        assert request(current, "/health") == (200, {"status": "ok", "version": spec["candidate"]})
        status, record = request(current, "/items", {"label": "重启后仍可读"})
        assert status == 201 and record["id"] > 0
    with server(spec["candidate"], db, root / "restart.port") as restarted:
        assert request(restarted, "/items/" + str(record["id"])) == (200, {"label": "重启后仍可读"})
print(json.dumps({"candidate": spec["candidate"], "previous": spec["previous"],
                  "stale_rejected": True, "persisted_after_restart": True, "verdict": "PASS"},
                 ensure_ascii=False))
