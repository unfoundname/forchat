"""Small SDK for user/third-party ForChat plugins.

A plugin only needs to post a TriggerEvent-shaped payload to the local gateway.
The core deliberately does not assume what the payload means.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .plugin_registry import PluginRegistry


class PluginClient:
    def __init__(self, endpoint: str = "http://127.0.0.1:8011", plugin_id: str = "",
                 token: str = "", timeout: float = 10.0) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.plugin_id = plugin_id
        self.token = token
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-ForChat-Token"] = self.token
        request = urllib.request.Request(self.endpoint + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"plugin gateway HTTP {exc.code}: {detail}") from exc

    def emit(self, kind: str, payload: dict[str, Any] | None = None, **options: Any) -> dict[str, Any]:
        if not self.plugin_id:
            raise ValueError("plugin_id is required")
        data = dict(payload or {})
        data["type"] = kind
        data.update({key: value for key, value in options.items() if value is not None})
        encoded = urllib.parse.quote(self.plugin_id, safe="")
        return self._request("POST", f"/plugins/{encoded}/ingest", data)

    def settings(self, trusted: bool | None = None, auto_execute: bool | None = None) -> dict[str, Any]:
        encoded = urllib.parse.quote(self.plugin_id, safe="")
        return self._request("POST", f"/plugins/{encoded}/settings", {
            key: value for key, value in {"trusted": trusted, "auto_execute": auto_execute}.items()
            if value is not None
        })

    def register(self, manifest: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/plugins/register", manifest)


def load_manifest(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return PluginRegistry.validate(data)


def from_manifest(path: str | Path, endpoint: str = "http://127.0.0.1:8011",
                  token: str = "") -> PluginClient:
    manifest = load_manifest(path)
    return PluginClient(endpoint=endpoint, plugin_id=str(manifest["id"]), token=token)
