"""Read or publish a single file while preserving its identity."""
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile


def native_path(path: Path) -> str:
    """Return an absolute path for filesystem calls, including long Windows paths."""
    absolute = str(path.absolute())
    if os.name != "nt" or absolute.startswith("\\\\?\\"):
        return absolute
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def native_child(root: Path, name: Path | str) -> Path | None:
    """Resolve a child for I/O, including links beyond Windows' short path limit."""
    logical = (root / name).resolve()
    if not logical.is_relative_to(root):
        return None
    resolved = Path(native_path(logical)).resolve()
    return resolved if resolved.is_relative_to(Path(native_path(root))) else None


@contextmanager
def open_resolved_file(resolve):
    """Read from the same regular file the caller's path policy resolved."""
    path = resolve()
    if path is None:
        raise FileNotFoundError
    with path.open("rb") as stream:
        identity = os.fstat(stream.fileno())
        canonical = resolve()
        if canonical is None or not os.path.samestat(identity, canonical.stat()):
            raise FileNotFoundError
        yield path, stream, identity


def write_atomic_text(target: Path, content: str, *, newline: str | None = None, before_replace=None) -> None:
    _write_atomic(target, content, mode="w", encoding="utf-8", newline=newline, before_replace=before_replace)


def write_atomic_bytes(target: Path, content: bytes, *, before_replace=None) -> None:
    _write_atomic(target, content, before_replace=before_replace, mode="wb")


def read_regular_file(path: Path, limit: int) -> bytes | None:
    """Read bounded local data from a plain file without following file links."""
    path = Path(native_path(path))

    def safe(info: os.stat_result) -> bool:
        return (stat.S_ISREG(info.st_mode) and not getattr(info, "st_reparse_tag", 0)
                and info.st_nlink == 1 and info.st_size <= limit)

    expected = path.lstat()
    if not safe(expected):
        return None
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not safe(opened) or (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
            return None
        content = stream.read(limit + 1)
    return content if len(content) <= limit else None


def _is_plain(info, kind) -> bool:
    return kind(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def ordinary_project_directory(root: Path, relative: Path) -> Path | None:
    target = root / relative
    physical = Path(native_path(target))
    if not target.is_absolute() or physical.resolve(strict=True) != physical:
        return None
    for parent in (*reversed(relative.parents), relative):
        if not _is_plain(os.lstat(native_path(root / parent)), stat.S_ISDIR):
            return None
    return target


def ordinary_project_file(root: Path, relative: Path) -> Path | None:
    if ordinary_project_directory(root, relative.parent) is None:
        return None
    target = root / relative
    info = os.lstat(native_path(target))
    return target if _is_plain(info, stat.S_ISREG) and info.st_nlink == 1 else None


def _write_atomic(target: Path, content: str | bytes, *, before_replace=None, **options) -> None:
    # The sibling temporary name can exceed MAX_PATH before the target does.
    target = Path(native_path(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False, **options) as handle:
            temporary = Path(handle.name)
            handle.write(content)
        if before_replace is not None:
            before_replace(temporary)
        temporary.replace(target)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
