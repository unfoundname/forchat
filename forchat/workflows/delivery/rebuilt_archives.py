"""Keep verified Git archives stable when an older build rewrites only ZIP timestamps."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import error as StructError
from struct import unpack_from
from zipfile import BadZipFile, ZipFile

from ...atomic_file import ordinary_project_file, read_regular_file, write_atomic_bytes
from ...workspace_scan import protected_path_problem


def _only_entry_times_changed(original, rebuilt):
    if len(original) != len(rebuilt) or not original.startswith(b"PK\x03\x04"):
        return False
    # Do not extract or compare just the names and CRCs. All bytes except the DOS
    # date/time in the two headers of each member must match the signed archive.
    normalized = bytearray(rebuilt)
    with ZipFile(BytesIO(original)) as archive:
        central = archive.start_dir
        for entry in archive.infolist():
            local = entry.header_offset
            if (local < 0 or local + 30 > archive.start_dir or original[local:local+4] != b"PK\x03\x04"
                    or original[central:central+4] != b"PK\x01\x02" or entry.flag_bits & 1):
                return False
            for offset in (local + 10, central + 12):
                normalized[offset:offset+4] = original[offset:offset+4]
            central += 46 + sum(unpack_from("<HHH", original, central + 28))
    return normalized == original


def signed_archives(root, candidates):
    """Bound this compatibility check. Larger or unverified files retain the normal Git checks."""
    remaining = 32 * 1024 * 1024
    originals = {}
    for name, digest in candidates:
        path = Path(name)
        if (path.suffix.lower() != ".zip" or path.anchor or ".." in path.parts or
                ".worktrees" in path.parts or protected_path_problem(path)):
            continue
        try:
            if target := ordinary_project_file(root, path):
                data = read_regular_file(target, remaining)
                if data and sha256(data).hexdigest() == digest:
                    originals[name] = data
                    remaining -= len(data)
        except (OSError, RuntimeError, ValueError):
            continue
    return originals


def keep_signed_archives(root, originals, log):
    retained = {}
    for name, original in originals.items():
        try:
            target = ordinary_project_file(root, Path(name))
            data = read_regular_file(target, len(original)) if target else None
            if target is None or not data or data == original or not _only_entry_times_changed(original, data):
                continue
            digest = sha256(data).hexdigest()
            saved = log.artifact(f"rebuild-{digest}.zip", data, preserve_versions=True)
            if (ordinary_project_file(root, Path(name)) != target
                    or read_regular_file(target, len(data)) != data):
                continue
            write_atomic_bytes(target, original)
            retained[name] = {"sha256": digest, "artifact": saved, "signed_sha256": sha256(original).hexdigest()}
        except (OSError, RuntimeError, ValueError, BadZipFile, StructError, NotImplementedError):
            continue
    return retained
