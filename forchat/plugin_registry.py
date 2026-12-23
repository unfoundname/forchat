"""Plugin manifest validation and on-disk registry."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import sys
import tempfile
import urllib.parse
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .app_paths import app_data_dir
from .plugin_contributions import validate_contributions

ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
DEFAULT_ROOT = ROOT / "plugins"
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
CAPABILITIES = {"ingest", "tool", "ui", "workflow", "provider", "service", "agent", "tools"}
PERMISSIONS = {
    "network", "filesystem", "clipboard", "browser", "process",
    "screen", "input", "audio", "camera", "secrets",
}
RUNTIMES = {"process", "inprocess"}


class PluginValidationError(ValueError):
    pass


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _public_address(host: str, port: int) -> str:
    if host.lower() in {"localhost", "localhost.localdomain"}:
        raise PluginValidationError("plugin URL must not target localhost")
    try:
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(host, port) if isinstance(item[4][0], str)})
    except OSError as exc:
        raise PluginValidationError(f"cannot resolve plugin host: {exc}") from exc
    if not addresses:
        raise PluginValidationError("plugin host resolved to no address")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise PluginValidationError("plugin URL must not target a private address")
    return addresses[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    _create_connection: Callable[..., socket.socket]
    source_address: tuple[str, int] | None
    _context: ssl.SSLContext
    def __init__(self, address: str, port: int, server_hostname: str) -> None:
        super().__init__(address, port, timeout=30, context=ssl.create_default_context())
        self._server_hostname = server_hostname

    def connect(self) -> None:
        sock = self._create_connection((self.host, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(sock, server_hostname=self._server_hostname)


def plugin_roots(root=None):
    """Explicit test/operator root, or the read-only distribution plus local installations."""
    if root is not None or (root := os.environ.get("FORCHAT_PLUGINS")):
        return (Path(root).resolve(),)
    return tuple(dict.fromkeys([DEFAULT_ROOT.resolve(), (app_data_dir() / "plugins").resolve()]))


class PluginRegistry:
    def __init__(self, root: Path | None = None) -> None:
        self.roots = plugin_roots(root)
        self.root = self.roots[-1]
        self.plugins: dict[str, dict[str, Any]] = {}
        self.invalid: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self.plugins = {}
        self.invalid = {}
        self.sources = {}
        for root in self.roots:
            for path in sorted(root.glob("*/plugin.json")):
                try:
                    manifest = self.validate(json.loads(path.read_text(encoding="utf-8")))
                    plugin_id = manifest["id"]
                    if plugin_id in self.plugins:
                        raise PluginValidationError(f"duplicate plugin {plugin_id}")
                    self.plugins[plugin_id] = manifest
                    self.sources[plugin_id] = root
                except (OSError, ValueError) as exc:
                    self.invalid[path.parent.name] = str(exc)[:240]

    @staticmethod
    def validate(manifest: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(manifest, dict):
            raise PluginValidationError("manifest must be an object")
        for field in ("manifest_version", "id", "name", "version", "api_version", "capabilities"):
            if field not in manifest:
                raise PluginValidationError(f"{field} is required")
        if manifest["manifest_version"] not in ("1", "2"):
            raise PluginValidationError("unsupported manifest_version")
        if manifest["api_version"] not in ("1", "2"):
            raise PluginValidationError("unsupported api_version")
        if not isinstance(manifest["id"], str) or not SAFE_ID.fullmatch(manifest["id"]):
            raise PluginValidationError("invalid plugin id")
        if not isinstance(manifest["name"], str) or not manifest["name"].strip():
            raise PluginValidationError("name must be a non-empty string")
        capabilities = manifest["capabilities"]
        if not isinstance(capabilities, list) or not capabilities or any(not isinstance(item, str) or item not in CAPABILITIES for item in capabilities):
            raise PluginValidationError("invalid capabilities")
        permissions = manifest.get("permissions", [])
        if not isinstance(permissions, list) or any(not isinstance(item, str) or item not in PERMISSIONS for item in permissions):
            raise PluginValidationError("invalid permissions")
        if "contributes" in manifest:
            if "ui" not in capabilities:
                raise PluginValidationError("UI contributions require the ui capability")
            try:
                validate_contributions(manifest["contributes"])
            except ValueError as exc:
                raise PluginValidationError(str(exc)) from exc
        if manifest["manifest_version"] == "2":
            version = manifest["version"]
            if not isinstance(version, str) or not version.strip() or len(version) > 120 or not version.isprintable():
                raise PluginValidationError("invalid plugin version")
            runtime = manifest.get("runtime")
            if runtime not in RUNTIMES:
                raise PluginValidationError("invalid runtime")
            provides = manifest.get("provides", [])
            requires = manifest.get("requires", {})
            if (not isinstance(provides, list) or len(provides) > 64
                    or any(not isinstance(key, str) or not SAFE_ID.fullmatch(key) for key in provides)
                    or len(set(provides)) != len(provides)):
                raise PluginValidationError("invalid or duplicate service declarations")
            if (not isinstance(requires, dict) or len(requires) > 64
                    or any(not isinstance(alias, str) or not SAFE_ID.fullmatch(alias)
                           or not isinstance(target, str) or target.count(":") > 1
                           or not all(SAFE_ID.fullmatch(part) for part in target.split(":"))
                           for alias, target in requires.items())):
                raise PluginValidationError("requires expects alias to service or service:provider")
            if provides and not {"service", "provider"}.intersection(capabilities):
                raise PluginValidationError("service contributions require service or provider capability")
            if ("terminal" in provides or any(s.split(":")[0] == "terminal" for s in requires.values())) and "process" not in permissions:
                raise PluginValidationError("terminal providers must declare process permission")
            entry = manifest.get("entry")
            if (not isinstance(entry, str) or not entry or Path(entry).anchor
                    or ".." in entry.replace("\\", "/").split("/") or ":" in entry or "\x00" in entry):
                raise PluginValidationError("entry must be a safe relative path")
        return dict(manifest)

    def get(self, plugin_id: str) -> dict[str, Any] | None:
        manifest = self.plugins.get(plugin_id)
        return dict(manifest) if manifest else None

    def list(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.plugins.values()]

    def register(self, manifest: dict[str, Any]) -> dict[str, Any]:
        manifest = self.validate(manifest)
        if self.sources.get(manifest["id"], self.root) != self.root:
            raise PluginValidationError("cannot replace a bundled plugin")
        target = self.root / manifest["id"] / "plugin.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(target)
        self.reload()
        return manifest

    def install(self, source: Path | str) -> dict[str, Any]:
        """Copy a local plugin directory into the registry root."""
        source = Path(source).expanduser().resolve()
        if not source.is_dir():
            raise PluginValidationError("plugin source must be a directory")
        if self.root.resolve() in source.parents or source == self.root.resolve():
            raise PluginValidationError("plugin source must be outside registry root")
        manifest_path = source / "plugin.json"
        try:
            manifest = self.validate(json.loads(manifest_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as exc:
            raise PluginValidationError(f"invalid plugin.json: {exc}") from exc
        declarative = (manifest["manifest_version"] == "1" and manifest.get("contributes")
                       and set(manifest["capabilities"]) == {"ui"} and manifest.get("entry") is None)
        if not declarative:
            entry = source / str(manifest.get("entry") or "plugin.py")
            if not entry.resolve().is_relative_to(source) or not entry.is_file():
                raise PluginValidationError(f"plugin entry not found: {entry.name}")
        target = self.root.resolve() / manifest["id"]
        if target.exists() or manifest["id"] in self.plugins:
            raise PluginValidationError(f"plugin {manifest['id']} already installed")
        self.root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".install-", dir=self.root))
        try:
            copied = staging / "plugin"
            shutil.copytree(source, copied, symlinks=False)
            copied.rename(target)
        except OSError as exc:
            raise PluginValidationError(f"plugin copy failed: {exc}") from exc
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        self.reload()
        return manifest

    def install_archive(self, archive: Path | str) -> dict[str, Any]:
        source = Path(archive).expanduser().resolve()
        if not source.is_file() or not zipfile.is_zipfile(source):
            raise PluginValidationError("plugin archive must be a zip file")
        max_mb = int(os.environ.get("FORCHAT_PLUGIN_ZIP_MB", "64"))
        with zipfile.ZipFile(source) as bundle:
            members = bundle.infolist()
            total = sum(item.file_size for item in members)
            if total > max_mb * 1024 * 1024:
                raise PluginValidationError(f"plugin archive exceeds {max_mb} MB")
            for item in members:
                name = Path(item.filename)
                if name.is_absolute() or ".." in name.parts:
                    raise PluginValidationError("plugin archive contains unsafe path")
            staging = Path(tempfile.mkdtemp(prefix="forchat-plugin-"))
            try:
                bundle.extractall(staging)
                candidates = [staging] + [path for path in staging.iterdir() if path.is_dir()]
                source_root = next(
                    (path for path in candidates if (path / "plugin.json").is_file()), None
                )
                if source_root is None:
                    raise PluginValidationError("plugin archive has no plugin.json")
                return self.install(source_root)
            finally:
                shutil.rmtree(staging, ignore_errors=True)

    def install_url(self, url: str, sha256: str | None = None) -> dict[str, Any]:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise PluginValidationError("plugin URL must be https")
        if parsed.hostname.lower() in {"localhost", "localhost.localdomain"}:
            raise PluginValidationError("plugin URL must not target localhost")
        if parsed.username or parsed.password:
            raise PluginValidationError("plugin URL must not contain credentials")
        port = parsed.port or 443
        address = _public_address(parsed.hostname, port)
        max_mb = int(os.environ.get("FORCHAT_PLUGIN_ZIP_MB", "64"))
        expected = (sha256 or "").strip().lower()
        if expected and not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise PluginValidationError("sha256 must be 64 hex characters")
        fd, temp_name = tempfile.mkstemp(prefix="forchat-plugin-", suffix=".zip")
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            target_path = parsed.path or "/"
            if parsed.query:
                target_path += f"?{parsed.query}"
            connection = _PinnedHTTPSConnection(address, port, parsed.hostname)
            try:
                connection.putrequest("GET", target_path, skip_host=True, skip_accept_encoding=True)
                connection.putheader("Host", parsed.hostname if port == 443 else f"{parsed.hostname}:{port}")
                connection.putheader("User-Agent", "ForChat-Plugin/1")
                connection.endheaders()
                response = connection.getresponse()
                if response.status != 200:
                    raise PluginValidationError(f"plugin download returned HTTP {response.status}")
                with temp_path.open("wb") as target:
                    total = 0
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_mb * 1024 * 1024:
                            raise PluginValidationError(f"plugin archive exceeds {max_mb} MB")
                        target.write(chunk)
            finally:
                connection.close()
            if expected and sha256_file(temp_path) != expected:
                raise PluginValidationError("plugin archive sha256 mismatch")
            return self.install_archive(temp_path)
        except OSError as exc:
            raise PluginValidationError(f"plugin download failed: {exc}") from exc
        finally:
            temp_path.unlink(missing_ok=True)
