"""Local plugin directory installation."""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.plugin_registry import PluginRegistry, PluginValidationError, sha256_file
from forchat.trigger_store import TriggerStore


def test_install_local_plugin() -> None:
    root = tmpdir()
    registry = PluginRegistry(root / "plugins")
    source = tmpdir()
    (source / "plugin.py").write_text("def register(ctx):\n    return None\n", encoding="utf-8")
    (source / "plugin.json").write_text(json.dumps({
        "manifest_version": "2",
        "id": "demo-plugin",
        "name": "Demo",
        "version": "0.1.0",
        "api_version": "2",
        "capabilities": ["tool"],
        "runtime": "process",
        "entry": "plugin.py",
        "permissions": ["process"],
    }), encoding="utf-8")
    manifest = registry.install(source)
    assert manifest["id"] == "demo-plugin"
    installed = root / "plugins" / "demo-plugin"
    assert (installed / "plugin.py").is_file()
    assert registry.get("demo-plugin") is not None
    try:
        registry.install(source)
    except PluginValidationError:
        return
    raise AssertionError("duplicate install must be rejected")


def test_install_zip_plugin() -> None:
    root = tmpdir()
    registry = PluginRegistry(root / "plugins")
    archive = tmpdir() / "demo.zip"
    manifest = {
        "manifest_version": "2",
        "id": "zip-plugin",
        "name": "Zip",
        "version": "0.1.0",
        "api_version": "2",
        "capabilities": ["tool"],
        "runtime": "process",
        "entry": "plugin.py",
        "permissions": ["process"],
    }
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("demo/plugin.json", json.dumps(manifest))
        bundle.writestr("demo/plugin.py", "def register(ctx):\n    return None\n")
    digest = sha256_file(archive)
    assert digest == hashlib.sha256(archive.read_bytes()).hexdigest()
    installed = registry.install_archive(archive)
    assert installed["id"] == "zip-plugin"
    assert (root / "plugins" / "zip-plugin" / "plugin.py").is_file()


def test_install_url_rejects_unsafe_targets() -> None:
    registry = PluginRegistry(tmpdir() / "plugins")
    for url in ("http://example.com/plugin.zip", "https://127.0.0.1/plugin.zip"):
        try:
            registry.install_url(url)
        except PluginValidationError:
            continue
        raise AssertionError(f"unsafe URL accepted: {url}")


def test_plugin_grants_persist() -> None:
    db = tmpdir() / "triggers.db"
    store = TriggerStore(db)
    store.set_plugin("demo", grants=["network", "filesystem"])
    store.close()
    reopened = TriggerStore(db)
    try:
        assert reopened.plugin("demo")["grants"] == ["filesystem", "network"]
    finally:
        reopened.close()


def main() -> int:
    return run("插件安装自检", [
        ("copy local plugin", test_install_local_plugin),
        ("install zip plugin", test_install_zip_plugin),
        ("unsafe URL", test_install_url_rejects_unsafe_targets),
        ("grants persist", test_plugin_grants_persist),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
