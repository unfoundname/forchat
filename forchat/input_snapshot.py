"""Pin a local input tree and publish its verified copy before execution."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

from .atomic_file import native_path
from .check_evidence import file_fingerprints


def _plain_kind(path: Path, kind) -> None:
    info = path.lstat()
    if not kind(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"输入须为普通目录或文件：{path}")


def _native_source(directory, ignore):
    """Use one filesystem spelling for hashing and copying. Filters see the original root."""
    root = Path(directory)
    native = Path(native_path(root))
    if ignore is None or native == root:
        return native, ignore

    def adapted(folder, names):
        return ignore(str(root / Path(folder).relative_to(native)), names)

    return native, adapted


def tree_manifest(directory: Path | str, *, ignore=None, max_entries=None, max_bytes=None) -> list[tuple[str, str | None]]:
    """Return the sorted regular tree and each file's digest."""
    root, ignore = _native_source(directory, ignore)
    _plain_kind(root, stat.S_ISDIR)
    manifest: list[tuple[str, str | None]] = []
    file_paths: list[str] = []

    def raise_walk_error(error):
        raise error

    for folder, subdirs, files in os.walk(root, onerror=raise_walk_error):
        base = Path(folder)
        if ignore:
            skip = ignore(folder, subdirs + files)
            subdirs[:] = [name for name in subdirs if name not in skip]
            files = [name for name in files if name not in skip]
        if max_entries is not None and len(manifest) + len(file_paths) + len(subdirs) + len(files) > max_entries:
            raise ValueError(f"输入目录超出指纹的文件数量上限：{root}")
        for name in subdirs:
            path = base / name
            _plain_kind(path, stat.S_ISDIR)
            manifest.append((path.relative_to(root).as_posix(), None))
        for name in files:
            path = base / name
            _plain_kind(path, stat.S_ISREG)
            file_paths.append(path.relative_to(root).as_posix())
    fingerprints = file_fingerprints(root, file_paths, max_bytes=max_bytes)
    if fingerprints is None:
        raise ValueError(f"输入目录不可读取或超出指纹的字节上限：{root}")
    manifest.extend(fingerprints.items())
    return sorted(manifest)


def output_tree(root: Path, name: str) -> dict[str, str]:
    """Fingerprint an actual product directory, without following links or collecting secrets."""
    from .workspace_scan import protected_path_problem

    path = root / name
    if not name or path == root or path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("输出目录必须位于当前工作区，且不能经过链接")

    def check(folder, names):
        for item in names:
            child = Path(folder) / item
            if protected_path_problem(child) or child.stat(follow_symlinks=False).st_nlink > 1 and child.is_file():
                raise ValueError("输出目录包含敏感文件或硬链接")
        return ()

    result = {(Path(name) / key).as_posix(): digest
              for key, digest in tree_manifest(path, ignore=check) if digest is not None}
    if not result:
        raise ValueError("输出目录没有可核验的文件")
    return result


def tree_sha256(directory: Path | str, *, ignore=None, max_entries=None, max_bytes=None) -> str:
    """Hash sorted relative directories, filenames and file content digests."""
    manifest = tree_manifest(directory, ignore=ignore, max_entries=max_entries, max_bytes=max_bytes)
    encoded = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def freeze_input_tree(source: Path, destination: Path, *, expected: str | None = None, ignore=None) -> str:
    if source.resolve() != source:
        raise ValueError(f"输入目录不能通过链接引用：{source}")
    nested = destination.resolve().is_relative_to(source)
    if nested:
        relative = destination.resolve().relative_to(source)
        if not ignore or not relative.parts or relative.parts[0] not in ignore(source, [relative.parts[0]]):
            raise ValueError("快照不能位于复制范围内")
    digest = tree_sha256(source, ignore=ignore)
    if expected is not None and digest != expected:
        raise ValueError(f"输入目录哈希不匹配：{source}")
    native_destination = Path(native_path(destination))
    if native_destination.exists():
        if tree_sha256(native_destination) != digest:
            raise ValueError("已暂存的输入与本次提交不一致")
        return digest
    native_destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".freeze-", dir=native_destination.parent) as temporary:
        staged = Path(temporary) / "tree"
        native_source, native_ignore = _native_source(source, ignore)
        shutil.copytree(native_source, staged, symlinks=True, ignore=native_ignore)
        if tree_sha256(staged) != digest:
            raise ValueError(f"输入目录在复制期间发生变化：{source}")
        staged.rename(native_destination)
    return digest
