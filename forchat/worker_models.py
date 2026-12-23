"""Frozen, credential-free route identities for a run and host-only provider bindings."""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Any

from .chat_providers import get_chat_provider
from .provider_selection import catalogue, model_binding, model_transport
from .providers.deepseek import DEFAULT_MODEL
from .services import ServiceUnavailable
from .workflow_package import SAFE_ID


def public_routes(data: dict, directory=None) -> dict:
    if "worker_models" in data:
        return data["worker_models"]
    directory = directory or catalogue()
    name = directory.default_id("model")
    try:
        label = get_chat_provider(data, name, directory)["models"][0]
    except ServiceUnavailable:
        # Settings stay editable after disabling a default. Execution still requires a live binding.
        label = os.environ.get("FORCHAT_MODEL") or data.get("FORCHAT_MODEL") or DEFAULT_MODEL
    model = name + ":" + label
    return {"default": model, "allowed": [model], "templates": {}}


def _selection(data, key, directory=None):
    if not isinstance(key, str) or ":" not in key:
        raise ValueError("请指定供应商和模型。")
    provider_id, model = key.split(":", 1)
    provider = get_chat_provider(data, provider_id, directory)
    if model not in provider["models"]:
        raise ValueError("模型不在该供应商的配置中。")
    return provider, model


def validate_routes(data, config, directory=None):
    if not isinstance(config, dict) or set(config) != {"allowed", "default", "templates"}:
        raise ValueError("请核对工作流模型配置。")
    allowed = config["allowed"]
    if not isinstance(allowed, list) or not 1 <= len(allowed) <= 192:
        raise ValueError("请选择允许派工的模型。")
    for key in allowed:
        provider, _ = _selection(data, key, directory)
        if not provider.get("managed") and not provider["api_key"]:
            raise ValueError(f"请为 {provider['name']} 配置密钥后再启用。")
    if config["default"] not in allowed:
        raise ValueError("默认模型必须在可用列表中。")
    templates = config["templates"]
    if not isinstance(templates, dict):
        raise ValueError("模板分配表无效。")
    for workflow, assignments in templates.items():
        if not isinstance(workflow, str) or not SAFE_ID.fullmatch(workflow) or not isinstance(assignments, dict):
            raise ValueError("工作流编号无效。")
        for template, value in assignments.items():
            if not isinstance(template, str) or not SAFE_ID.fullmatch(template) or value not in allowed:
                raise ValueError("模板分配需要已启用的模型。")
    return {"allowed": list(dict.fromkeys(allowed)), "default": config["default"], "templates": templates}


@dataclass(frozen=True)
class BoundModel:
    key: str
    model: str
    provider_id: str
    origin: str
    provider: Any = field(repr=False)
    stream_factory: Any = field(repr=False)


def bind_model(data, key, factory=None, *, fingerprint=None, directory=None):
    profile, name = _selection(data, key, directory)
    if profile.get("managed"):
        identity = f"plugin:{profile['id']}:{profile['version']}:{profile['revision']}"
    else:
        identity = profile["base_url"].rstrip("/")
    origin = hashlib.sha256(identity.encode()).hexdigest()
    if fingerprint and origin != fingerprint:
        raise ValueError(f"{key} 的供应商地址与运行启动时不同，未向新地址发送上下文。")
    if not profile.get("managed") and not profile["api_key"]:
        raise ValueError(f"模型 {key} 缺少本机凭据。")
    provider = model_binding(profile, directory=directory)
    stream = model_transport(provider, name, factory, configured=True)
    return BoundModel(key, name, profile["id"], origin, provider, stream)


class WorkerModels:
    def __init__(self, data, workflow, factory=None, *, snapshot=None, directory=None):
        if snapshot is None:
            routes = data["worker_models"]
            approved = dict.fromkeys(routes["allowed"])
            self.default = routes["default"]
            self.templates = dict(routes["templates"].get(workflow.name, {}))
        else:
            approved = snapshot["origins"]
            self.default = snapshot["default"]
            self.templates = dict(snapshot["templates"])
            if not set(approved).issubset(public_routes(data, directory)["allowed"]):
                raise ValueError("原运行使用的模型未在本机启用，请核对模型设置。")
        self.routes = {key: bind_model(data, key, factory, fingerprint=digest, directory=directory)
                       for key, digest in approved.items()}
        if self.default not in self.routes or not set(self.templates.values()).issubset(self.routes):
            raise ValueError("模型分配与任务记录不一致。")

    def close(self):
        for route in self.routes.values():
            if callable(close := getattr(route.provider, "close", None)):
                close()

    def snapshot(self):
        return {"default": self.default, "templates": self.templates.copy(),
                "origins": {key: route.origin for key, route in self.routes.items()}}

    def select(self, template, key=None):
        key = self.templates.get(template, self.default) if key is None else key
        if not isinstance(key, str) or key not in self.routes:
            raise ValueError("该模型未在本轮启用，请使用派工工具列出的模型。")
        return self.routes[key]


def project_provider(manager):
    """Use the selected default when preparing a project before any Worker exists."""
    store = getattr(manager, "settings_store", None)
    data = store.data if store else {}
    if config := data.get("worker_models"):
        selected = bind_model(data, config["default"], directory=getattr(store, "services", None))
        return selected.provider, selected.model
    provider = manager.provider_factory()
    return provider, os.environ.get("FORCHAT_MODEL") or getattr(provider, "default_model", "")


def run_routes(manager, definition, snapshot, resuming):
    store = getattr(manager, "settings_store", None)
    if not store or (resuming and not snapshot):
        return None
    factory = manager.project_stream_factory if manager.provider_factory is manager._stream_provider_factory else None
    return store.run_models(definition, factory, snapshot=snapshot)


def history_for_templates(insights, definition, run, default, routes):
    """Freeze both guidance and comparable observations before the first invitation."""
    from .run_charges import model_label
    from .worker_performance import claim_profiles, dispatch_notes

    if not routes and not default:
        return {}, {}
    labels = (
        {key: model_label(route.provider_id, route.model) for key, route in routes.routes.items()}
        if routes else {default: default}
    )
    notes, history = {}, {}
    for key, label in labels.items():
        profiles = insights.profiles(definition, model=label, exclude=run)["templates"]
        if evidence := claim_profiles(profiles):
            history[key] = evidence
        for name, value in dispatch_notes(profiles).items():
            if not routes or routes.select(name).key == key:
                notes[name] = value
    return notes, history
