"""Resolve per-turn chat endpoints without changing credentials of other runs."""
from __future__ import annotations

import os
from urllib.parse import urlsplit

from .provider_selection import catalogue, model_binding


def get_chat_provider(data: dict, provider_id: object, directory=None) -> dict:
    if not isinstance(provider_id, str):
        raise ValueError("未知的模型供应商")
    ref = (directory or catalogue()).resolve("model", provider_id)
    meta = ref.metadata
    if not meta.get("configurable"):
        return {"id": provider_id, "name": meta["label"], "models": list(meta["models"]),
                "managed": True, "version": ref.version, "revision":ref.revision, "base_url":"", "api_key":None}
    override = data.get("chat_providers", {}).get(provider_id, {})
    if provider_id == "deepseek":
        url = os.environ.get("FORCHAT_BASE_URL") or data.get("FORCHAT_BASE_URL") or "https://api.deepseek.com"
        models = [os.environ.get("FORCHAT_MODEL") or data.get("FORCHAT_MODEL") or meta["models"][0]]
        key = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("FORCHAT_API_KEY")
    elif provider_id == "openai":
        url, models, key = "https://api.openai.com/v1", meta["models"], os.environ.get("OPENAI_API_KEY")
    else:
        url, models, key = "", [], None
    # An inherited credential belongs only to the endpoint it was configured for.
    selected = override.get("base_url", url)
    return {"id": provider_id, "name": meta["label"], "base_url": selected,
            "models": list(override.get("models", models)),
            "api_key": override.get("api_key") or (key if selected.rstrip("/") == url.rstrip("/") else None)}


def public_chat_settings(data: dict, directory=None) -> dict:
    providers = []
    directory = directory or catalogue()
    for entry in directory.catalog("model"):
        profile = get_chat_provider(data, entry["id"], directory)
        profile["has_api_key"] = bool(profile.pop("api_key"))
        providers.append(profile)
    default = next((p for p in providers if p["id"] == "deepseek"), None)
    return {"chat_providers": providers, "chat_default": data.get("chat_default") or
            ({"provider_id": "deepseek", "model": default["models"][0]} if default else None)}


def _models(value) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 64:
        raise ValueError("请填写 1 至 64 个模型 ID")
    if any(not isinstance(m, str) or not m.strip() or len(m) > 160
           or not m.strip().isprintable() for m in value):
        raise ValueError("模型 ID 无效")
    return list(dict.fromkeys(m.strip() for m in value))


def _selection(data: dict, selection, directory=None) -> tuple[dict, str]:
    if not isinstance(selection, dict):
        raise ValueError("请选择供应商和模型")
    provider = get_chat_provider(data, selection.get("provider_id"), directory)
    model = selection.get("model")
    if not isinstance(model, str) or model not in provider["models"]:
        raise ValueError("模型不在该供应商的设置中，请重新选择")
    return provider, model


def updated_chat_settings(data: dict, payload: dict, directory=None) -> dict:
    updated = {}
    if "chat_provider" in payload:
        incoming = payload["chat_provider"]
        if not isinstance(incoming, dict):
            raise ValueError("供应商配置无效")
        current = get_chat_provider(data, incoming.get("id"), directory)
        if current.get("managed"):
            raise ValueError("由插件管理的模型不接受宿主的地址或密钥")
        provider_id = current["id"]
        url = incoming.get("base_url", current["base_url"])
        if not isinstance(url, str):
            raise ValueError("API 地址无效")
        url = url.strip().rstrip("/")
        parsed = urlsplit(url)
        if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
                or not (parsed.scheme == "https" or parsed.scheme == "http" and
                        parsed.hostname in {"localhost", "127.0.0.1", "::1"})):
            raise ValueError("API 地址须为 HTTPS 或本机 HTTP 地址")
        if provider_id == "openai" and url != "https://api.openai.com/v1":
            raise ValueError("自定义 API 地址请使用兼容服务")
        saved = dict(data.get("chat_providers", {}).get(provider_id, {}))
        incoming_key = incoming.get("api_key", "")
        if not isinstance(incoming_key, str):
            raise ValueError("API Key 格式无效")
        if current["base_url"].rstrip("/") != url:
            saved.pop("api_key", None)
        if incoming_key.strip():
            saved["api_key"] = incoming_key.strip()
        saved.update(base_url=url, models=_models(incoming.get("models", current["models"])))
        updated["chat_providers"] = {**data.get("chat_providers", {}), provider_id: saved}
    combined = {**data, **updated}
    if "chat_default" in payload:
        provider, model = _selection(combined, payload["chat_default"], directory)
        updated["chat_default"] = {"provider_id": provider["id"], "model": model}
    elif updated and data.get("chat_default", {}).get("provider_id") == provider_id:
        default = data["chat_default"]
        provider = get_chat_provider(combined, default["provider_id"], directory)
        if default["model"] not in provider["models"]:
            updated["chat_default"] = {"provider_id": provider["id"], "model": provider["models"][0]}
    return updated


def resolve_chat_turn(data: dict, selection: dict | None, directory=None):
    selection = selection if selection is not None else data.get("chat_default")
    if selection is None and "deepseek" not in data.get("chat_providers", {}):
        return None, None
    if selection is None:
        selection = public_chat_settings(data, directory)["chat_default"]
    provider, model = _selection(data, selection, directory)
    if not provider.get("managed") and not provider["api_key"]:
        raise ValueError(f"请先在设置中配置 {provider['name']} 的 API Key")
    return model, model_binding(provider, directory=directory)
