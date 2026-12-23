import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
from test_session_attachments import _isolated_manager, _request, _serve

from forchat.chat_providers import get_chat_provider, resolve_chat_turn
from forchat.env_scrub import clean_environ
from forchat.providers import tool_chunks
from forchat.settings_store import SettingsStore


def test_settings_keep_credentials_scoped_and_private(tmp_path, monkeypatch):
    store = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setenv("OPENAI_API_KEY", "account-environment-key")
    assert "OPENAI_API_KEY" not in clean_environ()
    profile = {"id": "compatible", "base_url": "http://127.0.0.1:8000/v1", "models": ["example"]}
    view = store.save({"chat_provider": {**profile, "api_key": "local-service-key"},
                       "chat_default": {"provider_id": "compatible", "model": "example"}})
    assert not any(key in json.dumps(view) for key in ("account-environment-key", "local-service-key"))
    restored = SettingsStore(store.path)
    model, selected = resolve_chat_turn(restored.data, None)
    assert (model, selected.inner.api_key, selected.inner.name) == ("example", "local-service-key", "compatible")
    assert get_chat_provider(restored.data, "compatible")["api_key"] == "local-service-key"
    restored.save({"chat_provider": {**profile, "api_key": ""}})
    assert get_chat_provider(restored.data, "compatible")["api_key"] == "local-service-key"
    restored.save({"chat_provider": {**profile, "base_url": "https://different.example/v1"}})
    with pytest.raises(ValueError, match="API Key"):
        resolve_chat_turn(restored.data, None)
    with pytest.raises(ValueError):
        store.save({"chat_provider": {"id": "openai", "models": ["a"], "base_url": "https://different.example"}})


def test_openai_protocol_uses_selected_model_and_tool_parameters(monkeypatch):
    monkeypatch.delenv("FORCHAT_MAX_TOKENS", raising=False)
    monkeypatch.setenv("FORCHAT_BASE_URL", "https://another.example")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    model, wrapper = resolve_chat_turn({}, {"provider_id": "openai", "model": "gpt-4.1"})
    provider = wrapper.inner
    assert provider.base_url == "https://api.openai.com/v1"
    captured = {}
    def create(**kwargs):
        captured.update(kwargs)
        return []
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    messages = [{"role": "assistant", "content": "result", "reasoning_content": "provider-specific"}]
    list(wrapper.stream(model, messages, [{"type": "function"}]))
    assert captured["model"] == model and captured["tools"] and captured["stream"]
    assert "extra_body" not in captured and "max_tokens" not in captured
    assert "max_completion_tokens" not in captured
    assert "reasoning_content" not in captured["messages"][0]
    provider.max_tokens = 4321
    list(wrapper.stream(model, messages))
    assert captured["max_completion_tokens"] == 4321
    def denied(**kwargs):
        error = RuntimeError("endpoint echoed fixture-key")
        error.status_code = 401
        raise error
    provider._client.chat.completions.create = denied
    with pytest.raises(RuntimeError, match="未授权") as rejected:
        list(wrapper.stream(model, messages))
    assert "fixture-key" not in str(rejected.value)


def test_dot_request_reaches_selected_chat_endpoint(tmp_path, monkeypatch):
    pytest.importorskip("openai")
    monkeypatch.setenv("no_proxy", "127.0.0.1", prepend=",")
    seen = []
    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), value))
            chunks = tool_chunks([("report", {"verdict": "PASS", "summary": "切换成功"})])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for chunk in chunks:
                body = {"id": "local", "object": "chat.completion.chunk", "created": 1,
                        "model": value["model"], **chunk}
                self.wfile.write(("data: " + json.dumps(body) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

    manager = _isolated_manager(tmp_path, monkeypatch, [])
    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as endpoint, _serve(manager) as origin:
        Thread(target=endpoint.serve_forever, daemon=True).start()
        try:
            _request(origin, "/settings", {"chat_provider": {
                "id": "compatible", "base_url": f"http://127.0.0.1:{endpoint.server_port}/v1",
                "models": ["fixture-chat"], "api_key": "local-test-bearer",
            }}).close()
            _request(origin, "/sessions/dot", {}).close()
            message = json.load(_request(origin, "/sessions/dot/messages", {"text": "测试"}))
            with _request(origin, "/sessions/dot/reply-stream", {"message_id": message["id"],
                          "provider_id": "compatible", "model": "fixture-chat"}) as response:
                frames = [json.loads(line[6:]) for line in response.read().decode().splitlines()
                          if line.startswith("data: ")]
            assert frames[-1]["message"]["text"] == "切换成功", frames
            path, auth, request = seen[0]
            assert (path, auth, request["model"]) == ("/v1/chat/completions", "Bearer local-test-bearer", "fixture-chat")
            assert request["tools"] and request["stream"] and "extra_body" not in request
            for journal in Path(manager.runs_root).parent.rglob("*.jsonl"):
                assert "local-test-bearer" not in journal.read_text(encoding="utf-8")
        finally:
            endpoint.shutdown()
