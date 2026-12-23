"""Restore explicit grants before loading a single plugin entry, including in a Worker."""
from __future__ import annotations

import json
from contextlib import closing


def _explicit(plugin_id):
    return f"plugin_explicit_grants.{plugin_id}"


def save_permissions(store, plugin_id, grants):
    # Existing databases stored only additional grants. Preserve that interpretation on first read.
    store.set_plugin(plugin_id, grants=sorted(grants))
    store.set_setting(_explicit(plugin_id), "1")


def restore_permissions(runtime, store):
    if store is None:
        from .trigger_store import TriggerStore, default_path
        path = default_path()
        if not path.is_file():
            return {}
        with closing(TriggerStore(path, read_only=True)) as profile:
            return restore_permissions(runtime, profile)
    if raw := store.get_setting("plugin_allowed_permissions"):
        try:
            runtime.set_allowed(set(json.loads(raw)))
        except (TypeError, ValueError, PermissionError):
            runtime.set_allowed(set())
    configured = {}
    for plugin_id, data in store.plugins().items():
        grants = set(data.get("grants") or ())
        if not store.get_setting(_explicit(plugin_id)):
            grants |= runtime.grants
        configured[plugin_id] = grants
    return configured
