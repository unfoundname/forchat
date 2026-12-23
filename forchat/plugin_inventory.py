"""A bounded, read-only projection. No code invocation or raw plugin diagnostics."""
from __future__ import annotations


def plugin_inventory(registry, store, state):
    fields = ("id", "name", "version", "description", "capabilities", "triggers",
              "permissions", "provides", "requires")
    rows = {m["id"]:m for m in registry.list()}
    plugins = state["plugins"]
    rows.update({name:item for name, item in plugins.items() if item["embedded"]})
    result = []
    for name, manifest in rows.items():
        item = plugins.get(name, {})
        row = {"id":name, "manifest":{k:manifest[k] for k in fields if k in manifest},
               "settings":store.plugin(name)}
        if item or manifest.get("manifest_version") == "2":
            status = item.get("status", "error" if name in state["errors"] else "stopped")
            row["lifecycle"] = {
                "status":status, "embedded":item.get("embedded", False),
                "granted":item.get("granted", []), "dependencies":item.get("dependencies", {}),
                "dependents":[pid for pid, info in plugins.items() if name in info["dependencies"].values()],
                "waiting":state["waiting"].get(name, ""),
            }
        result.append(row)
    return result


def list_services():
    from .plugin_runtime import ensure_started
    state = ensure_started().snapshot()
    for name, item in state["plugins"].items():
        print(f"{name:16} {item['status']:8} services={', '.join(item['provides']) or '-'} "
              f"tools={', '.join(item['tools']) or '-'}")
    for name, message in {**state["waiting"], **state["errors"]}.items():
        print(f"{name:16} {message}")
