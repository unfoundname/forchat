"""Local runtime settings for the desktop app.

Secrets are persisted only in an ignored, user-local file. The HTTP API never
returns the key itself, only whether one is configured.
"""
from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path
from typing import Any

from .app_paths import app_data_dir
from .chat_providers import public_chat_settings, updated_chat_settings
from .primitives.runtime_images import vision_enabled
from .provider_selection import (
    bind_services,
    catalogue,
    public_services,
    terminal_binding,
    worker_bindings,
)
from .session_store import discussion_access_mode
from .worker_models import WorkerModels, public_routes, validate_routes

_LEGACY_CONFIG = Path(__file__).resolve().parent.parent / ".forchat" / "settings.json"
KEYS = ("DEEPSEEK_API_KEY", "FORCHAT_BASE_URL", "FORCHAT_MODEL")
RUNTIME_KEYS = (
    "FORCHAT_DEFAULT_NETWORK",
    "FORCHAT_WORKTREES",
    "FORCHAT_MEMORY_MB",
    "FORCHAT_RUN_MEMORY_MB",
    "FORCHAT_RUN_CPU_SECONDS",
    "FORCHAT_RUN_DISK_MB",
    "FORCHAT_WEB_ALLOW_PRIVATE",
    "FORCHAT_VISION",
)
RESOURCE_FIELDS = {
    "memory_mb": "FORCHAT_MEMORY_MB",
    "run_memory_mb": "FORCHAT_RUN_MEMORY_MB",
    "run_cpu_seconds": "FORCHAT_RUN_CPU_SECONDS",
    "run_disk_mb": "FORCHAT_RUN_DISK_MB",
}
RESOURCE_DEFAULTS = {
    "memory_mb": 512,
    "run_memory_mb": 0,
    "run_cpu_seconds": 0,
    "run_disk_mb": 0,
}


class SettingsStore:
    def __init__(self, path: Path | None = None, *, services=None) -> None:
        self.services = services or catalogue()
        self.path = app_data_dir() / "settings.json" if path is None else Path(path)
        self._legacy_path = _LEGACY_CONFIG if path is None and not os.environ.get("FORCHAT_DATA_DIR") else None
        self.data: dict[str, Any] = {}
        self._lock = threading.RLock()
        self.env_at_start = {key: bool(os.environ.get(key)) for key in KEYS}
        self.reload()

    def reload(self) -> None:
        self.data = {}
        try:
            try:
                source = self.path.read_text(encoding="utf-8-sig")
            except FileNotFoundError:
                if self._legacy_path is None:
                    raise
                source = self._legacy_path.read_text(encoding="utf-8-sig")
            data = json.loads(source)
            if isinstance(data, dict):
                self.data = data
        except (OSError, ValueError):
            pass
        for key in KEYS:
            value = self.data.get(key)
            if value and not os.environ.get(key):
                os.environ[key] = value
        for key in RUNTIME_KEYS:
            value = self.data.get(key)
            if value is not None and not os.environ.get(key):
                os.environ[key] = str(value)

    def run_models(self, definition, factory=None, *, snapshot=None):
        with self._lock:
            if snapshot is None and not self.data.get("worker_models"):
                return None
            return WorkerModels(self.data, definition, factory, snapshot=snapshot, directory=self.services)

    def providers(self, snapshot=None, *, workflow=None):
        with self._lock:
            return bind_services(self.data, directory=self.services, snapshot=snapshot, workflow=workflow)

    def terminal(self):
        with self._lock:
            return terminal_binding(self.data, self.services)

    def public(self) -> dict[str, Any]:
        env_key = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("FORCHAT_API_KEY")
        local_key = self.data.get("DEEPSEEK_API_KEY")
        key_source = "local" if local_key else ("environment" if env_key else "none")
        model = os.environ.get("FORCHAT_MODEL")
        base_url = os.environ.get("FORCHAT_BASE_URL")
        return {
            **public_chat_settings(self.data, self.services),
            **public_services(self.data, self.services),
            "worker_models_configured": "worker_models" in self.data,
            "worker_models": public_routes(self.data, self.services),
            "model_revision": self.data.get("model_revision", ""),
            "transcription_provider_id": self.data.get("transcription_provider_id", ""),
            "transcription_model": self.data.get("transcription_model", ""),
            "discussion_access_mode": self.default_access_mode,
            "has_api_key": bool(env_key or local_key),
            "api_key_source": key_source,
            "model": model or "deepseek-flash",
            "model_source": "local" if self.data.get("FORCHAT_MODEL") else ("environment" if self.env_at_start.get("FORCHAT_MODEL") else "default"),
            "base_url": base_url or "https://api.deepseek.com",
            "base_url_source": "local" if self.data.get("FORCHAT_BASE_URL") else ("environment" if self.env_at_start.get("FORCHAT_BASE_URL") else "default"),
            "network_isolation": os.environ.get("FORCHAT_DEFAULT_NETWORK") == "none",
            "worktrees": os.environ.get("FORCHAT_WORKTREES") == "1",
            "vision": vision_enabled(),
            "memory_mb": int(os.environ.get("FORCHAT_MEMORY_MB", RESOURCE_DEFAULTS["memory_mb"])),
            "run_memory_mb": int(os.environ.get("FORCHAT_RUN_MEMORY_MB", "0")),
            "run_cpu_seconds": int(os.environ.get("FORCHAT_RUN_CPU_SECONDS", "0")),
            "run_disk_mb": int(os.environ.get("FORCHAT_RUN_DISK_MB", "0")),
        }

    @property
    def default_access_mode(self) -> str:
        return "full" if self.data.get("discussion_access_mode") == "full" else "workspace"

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return self._save(payload)

    def _save(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "model_revision" in payload and payload["model_revision"] != self.data.get("model_revision", ""):
            raise ValueError("另一个窗口已修改模型设置，请先重新打开设置核对。")
        chat_changes = updated_chat_settings(self.data, payload, self.services)
        if "worker_services" in payload:
            config = payload["worker_services"]
            dict(worker_bindings(self.services, config))
            chat_changes["worker_services"] = json.loads(json.dumps(config))
        if "service_providers" in payload:
            chosen = payload["service_providers"]
            if (not isinstance(chosen, dict) or not chosen or chosen.keys() - {"terminal", "compression"}
                    or not all(isinstance(v, str) and v for v in chosen.values())):
                raise ValueError("服务选择需要已注册的提供者")
            for kind, name in chosen.items():
                self.services.resolve(kind, name)
            chat_changes["service_providers"] = {**self.data.get("service_providers", {}), **chosen}
        if "provider_updates" in payload:
            changes = payload["provider_updates"]
            if not isinstance(changes, list) or len(changes) > 3 or "chat_provider" in payload:
                raise ValueError("供应商变更列表无效。")
            for incoming in changes:
                chat_changes.update(updated_chat_settings({**self.data, **chat_changes}, {"chat_provider": incoming}, self.services))
        if "worker_models" in payload or "chat_providers" in chat_changes and "worker_models" in self.data:
            chat_changes["worker_models"] = validate_routes(
                {**self.data, **chat_changes}, payload.get("worker_models", self.data.get("worker_models")), self.services)
        if chat_changes or any(k in payload for k in KEYS):
            chat_changes["model_revision"] = os.urandom(12).hex()
        speech = {}
        if "transcription_provider_id" in payload or "transcription_model" in payload:
            for field in ("transcription_provider_id", "transcription_model"):
                value = payload.get(field, self.data.get(field, ""))
                if not isinstance(value, str) or len(value) > 200 or (value and not value.isprintable()):
                    raise ValueError("语音供应商或模型名无效")
                speech[field] = value.strip()
            if bool(speech["transcription_provider_id"]) != bool(speech["transcription_model"]):
                raise ValueError("请选择语音供应商并填写转写模型")
            if speech["transcription_provider_id"] not in {"", "openai", "compatible"}:
                raise ValueError("请选择支持音频转写的 OpenAI 或兼容服务")
        access_mode = (discussion_access_mode(payload["discussion_access_mode"])
                       if "discussion_access_mode" in payload else None)
        saved = {**self.data, **chat_changes, **speech}
        updates: dict[str, str | None] = {}
        for key in KEYS:
            value = payload.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or "\x00" in value:
                raise ValueError("模型配置须为文本")
            text = value.strip()
            if key == "DEEPSEEK_API_KEY" and not text:
                continue
            if text:
                updates[key] = text
            elif key in self.data:
                updates[key] = None
        for field,key in (("network_isolation","FORCHAT_DEFAULT_NETWORK"),("worktrees","FORCHAT_WORKTREES"),
                          ("vision","FORCHAT_VISION")):
            if field not in payload:
                continue
            enabled = payload[field]
            if type(enabled) is not bool:
                raise ValueError(f"{field} 必须为开关")
            updates[key] = ("none" if enabled else "egress") if field == "network_isolation" else str(int(enabled))
        for field, env_key in RESOURCE_FIELDS.items():
            if field not in payload:
                continue
            try:
                number = int(payload[field])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field} must be an integer") from exc
            if number < 0 or (field == "memory_mb" and number == 0):
                raise ValueError(f"{field} must be positive")
            updates[env_key] = str(number)
        for key,value in updates.items():
            if value is None:
                saved.pop(key, None)
            else:
                saved[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        if access_mode is not None:
            saved["discussion_access_mode"] = access_mode
        temp.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            temp.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        temp.replace(self.path)
        for key,value in updates.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.data = saved
        return self.public()
