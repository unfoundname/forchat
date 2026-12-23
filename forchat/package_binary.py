"""Read Windows package proof from bytes without starting the package."""
import mmap
import os
import re
import stat
import struct
import zlib
from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath, PureWindowsPath
from zipfile import BadZipFile, ZipFile

from .atomic_file import native_path, open_resolved_file, ordinary_project_file

_MAX_PACKAGE_BYTES = 650 * 1024**2
_NSIS_MARKER = b"\xef\xbe\xad\xdeNullsoftInst"
_NSIS_HEADER_BYTES = 28
_7Z_MAGIC = b"7z\xbc\xaf\x27\x1c"


def pe_header_offset(stream, error: str) -> int:
    """Locate the common Windows PE signature in an open binary stream."""
    stream.seek(0)
    header = stream.read(64)
    if len(header) != 64 or header[:2] != b"MZ":
        raise ValueError(error)
    offset = int.from_bytes(header[60:64], "little")
    if offset < len(header):
        raise ValueError(error)
    stream.seek(offset)
    if stream.read(4) != b"PE\0\0":
        raise ValueError(error)
    return offset


@contextmanager
def _open_artifact(path: Path):
    path = path.absolute()

    def resolve():
        return ordinary_project_file(path.parent, Path(path.name))

    with open_resolved_file(resolve) as (_, stream, original):
        if not 0 < original.st_size <= _MAX_PACKAGE_BYTES:
            raise ValueError(f"artifact size outside the readback limit: {path.name}")
        yield stream, original.st_size
        current = os.fstat(stream.fileno())
        entry = resolve()
        if (entry is None or not os.path.samestat(original, entry.stat())
                or (current.st_size, current.st_mtime_ns) != (original.st_size, original.st_mtime_ns)):
            raise ValueError(f"artifact changed during readback: {path.name}")


def verify_portable_zip(archive: Path, payload: dict[str, str], *, expected_sha256: str, staging: Path) -> None:
    """Match a portable package to the regular files already staged for packaging."""
    with _open_artifact(archive) as (stream, _):
        if file_digest(stream, "sha256").hexdigest() != expected_sha256:
            raise ValueError("便携包与本次打包记录的摘要不一致")
        try:
            with ZipFile(stream) as zipped:
                members = zipped.infolist()
                names = set()
                files = {}
                for member in members:
                    name = member.filename.removesuffix("/")
                    parts = PurePosixPath(name).parts
                    if (member.orig_filename != member.filename or not parts
                            or PurePosixPath(name).is_absolute() or "/".join(parts) != name
                            or re.search(r'[<>:"\\|?*\x00-\x1f]', name)
                            or any(part in {"..", "."} or part.endswith((".", " "))
                                   or PureWindowsPath(part).is_reserved() for part in parts)):
                        raise ValueError("便携包含有非规范成员路径")
                    key = name.casefold()
                    kind = stat.S_IFMT(member.external_attr >> 16)
                    expected_kind = stat.S_IFDIR if member.is_dir() else stat.S_IFREG
                    if key in names or kind not in (0, expected_kind):
                        raise ValueError("便携包含有重复路径或非普通成员")
                    names.add(key)
                    if member.is_dir() and member.file_size:
                        raise ValueError("便携包的目录成员不能包含文件数据")
                    if not member.is_dir():
                        files[name] = member
                if files.keys() != payload.keys():
                    raise ValueError("便携包和待打包目录的文件清单不一致")
                # Bound the decompressed bytes by the actual, separately
                # fingerprinted staging files. Check all sizes before reading any.
                for name, member in files.items():
                    path = ordinary_project_file(staging, Path(name))
                    if not path:
                        raise ValueError(f"待打包目录中未找到普通文件 {name}")
                    expected_size = os.stat(native_path(path)).st_size
                    if member.file_size != expected_size:
                        raise ValueError(f"便携包和待打包目录的内容不一致，{name} 文件大小不一致"
                                         f"（包内 {member.file_size} 字节，目录中 {expected_size} 字节）")
                for name, member in files.items():
                    with zipped.open(member) as entry:
                        if file_digest(entry, "sha256").hexdigest() != payload[name]:
                            raise ValueError(f"便携包和待打包目录的内容不一致：{name}")
        except (BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise ValueError("无法读回便携包中的普通文件") from exc


def _nsis_header(view):
    size = len(view)
    if size < 1024:
        raise ValueError("not a bounded NSIS executable")
    pe = pe_header_offset(view, "not a Windows PE executable")
    if pe + 24 > size:
        raise ValueError("truncated PE header")
    machine, count, optional = struct.unpack_from("<HH12xH", view, pe + 4)
    if machine != 0x14c or not 1 <= count <= 32:
        raise ValueError("not the expected NSIS x86 bootloader")
    table = pe + 24 + optional
    if table + 40 * count > size:
        raise ValueError("truncated PE section table")
    raw_end = table + 40 * count
    for i in range(count):
        length, offset = struct.unpack_from("<II", view, table + 40 * i + 16)
        raw_end = max(raw_end, offset + length)
    marker = view.find(_NSIS_MARKER, raw_end + 4, min(raw_end + 516, size - 12))
    if marker < 0 or marker - 4 + _NSIS_HEADER_BYTES > size - 4:
        raise ValueError("missing NSIS first header")
    start = marker - 4
    span = struct.unpack_from("<I", view, marker + 20)[0]
    flags = struct.unpack_from("<I", view, start)[0]
    expected_crc = struct.unpack_from("<I", view, size - 4)[0]
    if start % 512 or flags & ~15 or flags & 4 or start + span != size:
        raise ValueError("invalid NSIS flags or span")
    with memoryview(view)[512:-4] as content:
        if zlib.crc32(content) != expected_crc:
            raise ValueError("invalid NSIS CRC32")
    return {"offset": start, "bytes": size, "span": span, "flags": flags, "crc32": f"{expected_crc:08x}"}


def _matches_deflate(view, offset, packed, stream, size):
    """Compare a single bounded raw Deflate stream, never expanding it into a file."""
    end = offset + packed
    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
    stream.seek(0)
    try:
        while offset < end or decoder.unconsumed_tail:
            chunk = decoder.unconsumed_tail or view[offset:min(end, offset + 65536)]
            if not decoder.unconsumed_tail:
                offset += len(chunk)
            plain = decoder.decompress(chunk, 65536)
            if stream.read(len(plain)) != plain:
                return False
            if decoder.eof:
                return not decoder.unused_data and offset == end and stream.tell() == size
    except zlib.error:
        return False
    return False


def _deflated_records(view, start, stream, size):
    # The high bit of the length marks a compressed block. Only test actual
    # record boundaries, never a byte pattern inside the x64 archive.
    while start + 4 <= len(view) - 4:
        field = struct.unpack_from("<I", view, start)[0]
        length = field & 0x7FFFFFFF
        start += 4
        if not length or start + length > len(view) - 4:
            return
        if field & 0x80000000 and _matches_deflate(view, start, length, stream, size):
            yield start, length
        start += length


def _stored_record(view, start, stream, size, label: str, *, allow_deflate=False):
    stream.seek(0)
    prefix = stream.read(64)
    origin = view.find(prefix, start + 4, len(view) - 4)
    matched = None
    while origin >= 0:
        if (origin + size <= len(view) - 4
                and struct.unpack_from("<I", view, origin - 4)[0] == size):
            if matched is not None:
                raise ValueError(f"more than one stored NSIS record for {label}")
            matched = origin
        origin = view.find(prefix, origin + 1, len(view) - 4)
    compressed = None
    if allow_deflate:
        for offset, packed in _deflated_records(view, start, stream, size):
            if matched is not None or compressed is not None:
                raise ValueError(f"more than one stored NSIS record for {label}")
            compressed = (offset, packed)
    stream.seek(0)
    digest = file_digest(stream, "sha256").hexdigest()
    if compressed is not None:
        return {"data_offset": compressed[0], "packed_bytes": compressed[1],
                "compression": "deflate", "bytes": size, "sha256": digest}
    if matched is None:
        raise ValueError(f"missing bounded stored NSIS record for {label}")
    with memoryview(view)[matched:matched + size] as content:
        if sha256(content).hexdigest() != digest:
            raise ValueError(f"embedded {label} differs from its artifact")
    return {"data_offset": matched, "bytes": size, "sha256": digest}


def verify_nsis_package(installer: Path, uninstaller: Path, archive: Path, *,
                        uninstaller_sha256: str, archive_sha256: str,
                        installer_sha256: str | None = None) -> dict:
    """Verify the x64 archive and raw or Deflate-compressed Electron NSIS uninstaller."""
    with (_open_artifact(installer) as (setup, _),
          _open_artifact(uninstaller) as (remove, remove_size),
          _open_artifact(archive) as (payload, payload_size),
          mmap.mmap(setup.fileno(), length=0, access=mmap.ACCESS_READ) as view,
          mmap.mmap(remove.fileno(), length=0, access=mmap.ACCESS_READ) as remove_view):
        header = _nsis_header(view)
        if header["flags"] & 1 or not (_nsis_header(remove_view)["flags"] & 1):
            raise ValueError("NSIS installer and uninstaller flags do not match their roles")
        if payload.read(len(_7Z_MAGIC)) != _7Z_MAGIC:
            raise ValueError("embedded x64 archive is not a 7z artifact")
        digest = sha256(view).hexdigest()
        if installer_sha256 is not None and digest != installer_sha256:
            raise ValueError("installer differs from its previous receipt")
        start = header["offset"] + _NSIS_HEADER_BYTES
        embedded_uninstaller = _stored_record(view, start, remove, remove_size, "uninstaller", allow_deflate=True)
        embedded_x64_archive = _stored_record(view, start, payload, payload_size, "x64 archive")
        first, second = sorted((embedded_uninstaller, embedded_x64_archive), key=lambda record: record["data_offset"])
        if first["data_offset"] + first.get("packed_bytes", first["bytes"]) > second["data_offset"] - 4:
            raise ValueError("stored NSIS records overlap")
        if embedded_uninstaller["sha256"] != uninstaller_sha256:
            raise ValueError("embedded uninstaller differs from its compiler receipt")
        if embedded_x64_archive["sha256"] != archive_sha256:
            raise ValueError("embedded x64 archive differs from its compiler receipt")
        return {"installer": {"path": str(installer), "sha256": digest, **header},
                "embedded_uninstaller": embedded_uninstaller, "embedded_x64_archive": embedded_x64_archive}
