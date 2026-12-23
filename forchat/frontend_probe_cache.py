"""Reuse host-built browser assets for probes of the same locked candidate."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from .atomic_file import read_regular_file, write_atomic_text
from .input_snapshot import freeze_input_tree, tree_sha256


_TREE_LIMITS = {"max_entries": 4096, "max_bytes": 64 * 1024 * 1024}
_MAX_PREVIEWS = 32


def preview_identity(archive, recipe, build, archive_digest):
    package = recipe.get("package_dir", ".")
    if not isinstance(package, str):
        return None
    lock_path = (PurePosixPath(package) / "pnpm-lock.yaml").as_posix()
    try:
        with ZipFile(io.BytesIO(archive)) as zipped:
            lock = zipped.getinfo(lock_path)
            if lock.is_dir() or lock.file_size > 32 * 1024 * 1024:
                return None
            lock_digest = hashlib.sha256(zipped.read(lock)).hexdigest()
    except (BadZipFile, KeyError):
        return None
    identity = {
        "archive_sha256": archive_digest, "verifier_build": build, "package_dir": package,
        "vite_config": recipe["vite_config"], "dependency_lock_sha256": lock_digest,
    }
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return key, identity


def load_preview(run_dir, identity):
    key, expected = identity
    folder = run_dir / "probe-previews" / key
    try:
        if folder.resolve() != folder:
            return None
        data = read_regular_file(folder / "manifest.json", 4096)
        if data is None:
            return None
        manifest = json.loads(data)
        assets = folder / "web"
        if (manifest["identity"] != expected
                or manifest["asset_sha256"] != tree_sha256(assets, **_TREE_LIMITS)):
            return None
        return assets, manifest["asset_sha256"]
    except (OSError, TypeError, ValueError, KeyError):
        return None


def publish_preview(run_dir, identity, dist, dependency_lock_sha256):
    key, expected = identity
    if expected["dependency_lock_sha256"] != dependency_lock_sha256:
        return
    parent = run_dir / "probe-previews"
    target = parent / key
    try:
        if parent.resolve() != parent or target.exists():
            return
        parent.mkdir(exist_ok=True)
        if sum(item.is_dir() for item in parent.iterdir()) >= _MAX_PREVIEWS:
            return
        asset_sha256 = tree_sha256(dist, **_TREE_LIMITS)
        # Publish the validated bytes and their manifest as one immutable entry.
        with TemporaryDirectory(prefix=".build-", dir=parent) as temporary:
            staging = Path(temporary) / "entry"
            freeze_input_tree(dist, staging / "web", expected=asset_sha256)
            manifest = {"identity": expected, "asset_sha256": asset_sha256}
            write_atomic_text(staging / "manifest.json", json.dumps(manifest, ensure_ascii=False))
            staging.rename(target)
    except (OSError, ValueError):
        # Cache contention, unsupported assets, or insufficient disk are all optional.
        return
