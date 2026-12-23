"""HTTP secret-handle adapter self-check."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run

from forchat.primitives import SecretBroker
from forchat.secrets_http import secrets_delete, secrets_post


class _Handler:
    def __init__(self, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.response: tuple[int, dict] | None = None

    def _json(self, code: int, payload: dict) -> None:
        self.response = (code, payload)


def test_secret_http_handle() -> None:
    broker = SecretBroker()
    handler = _Handler({"name": "TOKEN", "value": "s3cr3t", "scope": "run"})
    secrets_post(handler, broker)
    assert handler.response is not None
    code, payload = handler.response
    assert code == 201
    assert "value" not in payload
    handle = payload["handle"]
    assert broker.resolve(handle, scope="run") == "s3cr3t"
    revoke = _Handler({})
    secrets_delete(revoke, broker, handle)
    assert revoke.response[0] == 200
    assert revoke.rfile.tell() == int(revoke.headers["Content-Length"])
    try:
        broker.resolve(handle, scope="run")
    except PermissionError:
        return
    raise AssertionError("revoked handle must not resolve")


def main() -> int:
    return run("Secret HTTP 自检", [
        ("handle 创建/撤销", test_secret_http_handle),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
