"""Stage pnpm workspace manifests and publish dependencies within one worktree."""

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from .atomic_file import native_path, read_regular_file

WORKSPACE_CONFIG = "pnpm-workspace.yaml"
_GROUPS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
_MANIFEST_KEYS = {"name", "version", "private", "peerDependenciesMeta", *_GROUPS}
_SKIP_DIRS = {".git", ".worktrees", ".forchat-backups", ".forchat-sandbox-tmp", "node_modules"}


def workspace_project_root(tree: Path, boundary: Path) -> Path:
    for directory in (tree, *tree.parents):
        if not directory.is_relative_to(boundary):
            break
        config = directory / WORKSPACE_CONFIG
        if config.is_file() or config.is_symlink():
            return directory
        if (directory / ".git").exists():
            break
    return tree


def _read(path: Path, limit: int) -> bytes:
    contents = read_regular_file(path, limit)
    if contents is None:
        raise ValueError(f"workspace 输入必须是普通文件：{path.name}")
    return contents


def _directory_link(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0))


def _manifests(tree: Path) -> dict[Path, bytes]:
    manifests = {}
    for name, directories, files in os.walk(tree):
        folder = Path(name)
        directories[:] = [child for child in directories
                          if child not in _SKIP_DIRS and not child.startswith(".forchat-deps-")
                          and not _directory_link((folder / child).lstat())]
        if "package.json" in files:
            path = folder / "package.json"
            manifests[folder.relative_to(tree)] = _read(path, 2**20)
    return manifests


def _yaml_mapping(source: bytes, description: str) -> dict:
    import yaml

    try:
        result = yaml.load(source, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except (ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"{description} 不是有效的 YAML") from exc
    if result is None:
        return {}
    if not isinstance(result, dict):
        raise ValueError(f"{description} 必须是 YAML 对象")
    return result


def _workspace_config(source: bytes) -> dict:
    config = _yaml_mapping(source, WORKSPACE_CONFIG)
    if set(config) & {"catalog", "catalogs", "overrides", "patchedDependencies", "packageExtensions"}:
        raise ValueError("workspace 使用了受管安装尚未支持的依赖解析设置")
    packages = config.get("packages")
    if packages is None:
        return {}
    if not isinstance(packages, list):
        raise ValueError("pnpm workspace 的 packages 必须是路径列表")
    for pattern in packages:
        if not isinstance(pattern, str) or not pattern:
            raise ValueError("pnpm workspace 的 packages 必须是路径列表")
        path = PureWindowsPath(pattern.removeprefix("!"))
        if path.drive or path.root or ".." in path.parts or ":" in pattern:
            raise ValueError("pnpm workspace 路径必须在当前工作树内")
    # The runner owns the installer configuration and ignores lifecycle scripts.
    return {"packages": packages}


@dataclass(frozen=True)
class WorkspaceDependencies:
    tree: Path
    config: bytes
    manifests: dict[Path, bytes]
    lock: bytes

    @classmethod
    def read(cls, tree: Path):
        config = _read(tree / WORKSPACE_CONFIG, 2**20)
        lock = tree / "pnpm-lock.yaml"
        return cls(tree, config, _manifests(tree), _read(lock, 32 * 2**20) if lock.exists() or lock.is_symlink() else b"")

    def fingerprint(self, lock: bytes) -> str:
        digest = hashlib.sha256(b"heavy-node-workspace-v1\0" + self.config + b"\0" + lock)
        for package, contents in sorted(self.manifests.items()):
            digest.update(package.as_posix().encode("utf8") + b"\0" + contents + b"\0")
        return digest.hexdigest()

    def stage(self, scratch: Path) -> None:
        config = _workspace_config(self.config)
        (scratch / WORKSPACE_CONFIG).write_text(json.dumps(config), "utf8")
        for package, contents in self.manifests.items():
            manifest = json.loads(contents)
            if not isinstance(manifest, dict):
                raise ValueError(f"workspace 包清单必须是 JSON 对象：{package}")
            directory = scratch / package
            directory.mkdir(parents=True, exist_ok=True)
            fields = {key: value for key, value in manifest.items() if key in _MANIFEST_KEYS}
            (directory / "package.json").write_text(json.dumps(fields), "utf8")

    def selected_packages(self, scratch: Path, listing: str) -> set[Path]:
        selected = {_staged_path(item["path"], scratch) for item in json.loads(listing)}
        if not selected or not selected <= self.manifests.keys():
            raise ValueError("pnpm 发现了超出工作树输入的 workspace 包")
        for package in selected:
            manifest = json.loads(self.manifests[package])
            if set(manifest.get("pnpm", {})) & {"overrides", "patchedDependencies", "packageExtensions"}:
                raise ValueError(f"workspace 包使用了受管安装尚未支持的依赖解析设置：{package}")
            for group in _GROUPS:
                dependencies = manifest.get(group, {})
                if not isinstance(dependencies, dict):
                    raise ValueError(f"workspace 依赖声明必须是包名和版本映射：{package}")
                for name, spec in dependencies.items():
                    validate_dependency(name, spec, workspace=True)
        if self.lock:
            self.validate_lock(selected, self.lock)
        return selected

    def validate_lock(self, selected: set[Path], raw_lock: bytes) -> None:
        lock = _yaml_mapping(raw_lock, "pnpm-lock.yaml")
        importers = lock.get("importers", {})
        if not isinstance(importers, dict) or set(importers) != {package.as_posix() for package in selected}:
            raise ValueError("pnpm 锁文件的包集合与当前 workspace 不一致")
        for package, importer in importers.items():
            for group in _GROUPS:
                for dependency in importer.get(group, {}).values():
                    version = dependency.get("version", "")
                    for value in (dependency.get("specifier", ""), version):
                        if isinstance(value, str) and value.startswith(("file:", "git+", "http:", "https:")):
                            raise ValueError("受管安装不支持 workspace 之外的依赖源")
                    if not isinstance(version, str) or not version.startswith("link:"):
                        continue
                    target = PureWindowsPath(version[5:])
                    if target.drive or target.root or not str(dependency.get("specifier", "")).startswith("workspace:"):
                        raise ValueError("仅允许引用当前工作树中已声明的 workspace 包")
                    # Resolve the link lexically so an old checkout cannot change its destination.
                    absolute = Path(os.path.abspath(self.tree / package / Path(target.as_posix())))
                    if not absolute.is_relative_to(self.tree) or absolute.relative_to(self.tree) not in selected:
                        raise ValueError("pnpm 锁文件的 workspace 链接超出包集合")
        for dependency in lock.get("packages", {}).values():
            if set(dependency.get("resolution", {})) & {"tarball", "directory", "repo"}:
                raise ValueError("受管安装不支持 workspace 之外的依赖源")

    def publish(self, scratch: Path, selected: set[Path], lock: bytes) -> None:
        if self != self.read(self.tree):
            raise ValueError("workspace 依赖输入在安装期间变更")
        directory = self.tree / (".forchat-deps-" + uuid4().hex)
        directory.mkdir()
        published = []
        wrote_lock = False

        def workspace_link(entry: Path) -> Path:
            link = Path(os.readlink(entry))
            if not link.is_absolute():
                link = Path(os.path.abspath(entry.parent / link))
            resolved = _staged_path(str(link), scratch)
            if resolved not in selected:
                raise ValueError(f"依赖包含超出已声明 workspace 包的链接：{entry.name}")
            return self.tree / resolved

        try:
            plans = []
            for package in sorted(selected):
                source = scratch / package / "node_modules"
                if not source.exists():
                    continue
                dest = self.tree / package / "node_modules"
                if dest.exists() or dest.is_symlink() or dest.resolve() != dest:
                    raise ValueError(f"已有未匹配的 node_modules：{package}")
                stage = directory / package / "node_modules"
                copy_dependency_tree(source, stage, workspace_link=workspace_link)
                plans.append((stage, dest))
            (directory / "node_modules/.forchat-runtime/inputs.sha256").write_text(self.fingerprint(lock), "ascii")
            if self != self.read(self.tree):
                raise ValueError("workspace 依赖输入在安装期间变更")
            if not self.lock:
                with (self.tree / "pnpm-lock.yaml").open("xb") as target:
                    wrote_lock = True
                    target.write(lock)
            for stage, dest in plans:
                stage.rename(dest)
                published.append(dest)
        except BaseException:
            for dest in reversed(published):
                shutil.rmtree(native_path(dest))
            if wrote_lock:
                (self.tree / "pnpm-lock.yaml").unlink()
            raise
        finally:
            shutil.rmtree(native_path(directory))


def validate_dependency(name, spec, *, workspace=False) -> None:
    if not re.fullmatch(r"(?:@[\w.-]+/)?[\w-][\w.-]*", name):
        raise ValueError(f"Unsupported registry package name: {name}")
    version = spec.removeprefix("workspace:") if workspace and isinstance(spec, str) else spec
    if not isinstance(version, str) or not re.fullmatch(r"[\d\w.*~^<>= |+@/-]+" if workspace else r"[\d\w.*~^<>= |+-]+", version):
        raise ValueError(f"Unsupported registry version spec: {spec}")
    if workspace and version == spec and ("/" in version or "@" in version):
        raise ValueError(f"Unsupported registry version spec: {spec}")


def _staged_path(value: str, scratch: Path) -> Path:
    plain = value.removeprefix("\\\\?\\")
    if plain[:7].lower() == "global\\":
        plain = plain[7:]
    path = Path(plain)
    if path.is_relative_to(scratch):
        return path.relative_to(scratch)
    if os.name == "nt" and path.drive != scratch.drive:
        # The project AppContainer reports paths under its temporary DOS drive.
        alias = Path(path.anchor) / scratch.relative_to(scratch.parent.parent)
        if path.is_relative_to(alias):
            return path.relative_to(alias)
    raise ValueError(f"依赖路径超出受管 pnpm 临时目录：{value}")


def copy_dependency_tree(source: Path, dest: Path, *, regular_only=False, workspace_link=None) -> None:
    """Copy a dependency layout, optionally rebuilding workspace links at their new location."""
    source = Path(native_path(source))
    dest = Path(native_path(dest))
    if _directory_link(source.lstat()):
        raise ValueError("受管依赖目录路径经过链接")
    links = {}

    def check_entries(directory, names):
        skip = []
        for name in names:
            entry = Path(directory) / name
            info = entry.lstat()
            if _directory_link(info):
                if workspace_link is None:
                    raise ValueError(f"受管 hoisted 依赖包含文件链接：{name}")
                links[entry.relative_to(source)] = workspace_link(entry)
                skip.append(name)
            elif regular_only and not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
                raise ValueError(f"冻结依赖包含非独立普通文件：{name}")
        return skip

    shutil.copytree(source, dest, ignore=check_entries)
    for relative, package in links.items():
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(package), str(dest / relative))
        else:
            (dest / relative).symlink_to(package, target_is_directory=True)
