"""Submit Chromium audio through the desktop API to an explicitly configured speech endpoint."""
import base64
import json
import threading
from email import message_from_bytes
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from test_session_attachments import _isolated_manager, _request, _serve


def test_transcription_uses_selected_provider_without_creating_a_message(tmp_path, monkeypatch):
    manager = _isolated_manager(tmp_path, monkeypatch, lambda _: [])
    fixture = (Path(__file__).parent / "fixtures" / "recording-opus.webm").read_bytes()
    payload = {"data": base64.b64encode(fixture).decode("ascii")}
    seen = []

    class Speech(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            parts = message_from_bytes(
                ("Content-Type: " + self.headers["Content-Type"] + "\r\n\r\n").encode() + body, policy=default
            ).iter_parts()
            fields = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in parts}
            seen.append((self.path, self.headers.get("Authorization"), fields))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"text": "转成草稿"}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Speech) as upstream, _serve(manager) as base:
        worker = threading.Thread(target=upstream.serve_forever, daemon=True)
        worker.start()
        try:
            with pytest.raises(HTTPError) as disabled:
                _request(base, "/audio/transcriptions", payload)
            assert disabled.value.code == 400 and not seen
            with _request(base, "/settings", {
                "chat_provider": {"id": "compatible", "base_url": f"http://127.0.0.1:{upstream.server_port}/v1",
                                  "api_key": "local-fixture", "models": ["chat"]},
                "transcription_provider_id": "compatible", "transcription_model": "speech",
            }) as response:
                assert json.load(response)["transcription_model"] == "speech"
            req = Request(base + "/audio/transcriptions", json.dumps(payload).encode(),
                          headers={"Origin": "https://example.org", "Content-Type": "application/json"})
            with pytest.raises(HTTPError) as cross_origin:
                urlopen(req, timeout=3)
            assert cross_origin.value.code == 403
            with pytest.raises(HTTPError) as invalid:
                _request(base, "/audio/transcriptions", {"data": "eA=="})
            assert invalid.value.code == 400 and not seen
            with _request(base, "/audio/transcriptions", payload) as response:
                assert json.load(response) == {"text": "转成草稿"}
            assert seen == [("/v1/audio/transcriptions", "Bearer local-fixture",
                             {"model": b"speech", "file": fixture})]
            assert not list((tmp_path / "sessions").rglob("*.webm"))
        finally:
            upstream.shutdown()
            worker.join()
