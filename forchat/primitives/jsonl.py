"""Shared JSON Lines framing for event journals and Worker checkpoints."""
from __future__ import annotations

import json
import os
from typing import Any, BinaryIO


def append_jsonl_record(handle: BinaryIO, record: dict[str, Any], *, inspect_tail: bool = True) -> int:
    """Write one record without merging it into a predecessor's torn tail."""
    encoded = (json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    if inspect_tail and handle.seek(0, os.SEEK_END):
        handle.seek(-1, os.SEEK_END)
        if handle.read(1) != b"\n":
            encoded = b"\n" + encoded
    size = handle.write(encoded)
    handle.flush()
    return size


def decode_jsonl_record(line: bytes) -> dict[str, Any] | None:
    try:
        record = json.loads(line.decode("utf-8"))
    except ValueError:
        return None
    return record if isinstance(record, dict) else None
