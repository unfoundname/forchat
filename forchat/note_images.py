"""Validation and durable asset metadata for a raster note."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .event_schema import MAX_PAYLOAD_BYTES
from .session_attachments import decode_image


NOTE_IMAGE_MAX_MIB = 6
NOTE_IMAGE_MAX_BYTES = NOTE_IMAGE_MAX_MIB * 1024 * 1024
NOTE_CAPTURE_MAX_BYTES = ((NOTE_IMAGE_MAX_BYTES + 2) // 3) * 4 + MAX_PAYLOAD_BYTES
EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_IMAGE_ROUTE = "/plugins/notes/items/{}/image"


def image_path(note_path: Path, identity: str, media_type: str) -> Path:
    return note_path.with_name(identity + EXTENSIONS[media_type])


def image_info(identity: str, media_type: object, sha256: object) -> dict[str, str]:
    if (not isinstance(media_type, str) or media_type not in EXTENSIONS
            or not isinstance(sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", sha256)):
        raise ValueError("图片摘录元数据无效")
    return {"url": _IMAGE_ROUTE.format(identity), "mediaType": media_type, "sha256": sha256}


def parse_note_image(raw: object) -> tuple[str, bytes] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"dataUrl"} or not isinstance(raw["dataUrl"], str):
        raise ValueError("图片摘录格式无效")
    head, _, encoded = raw["dataUrl"].partition(",")
    media_type, separator, encoding = head.removeprefix("data:").partition(";")
    if not head.startswith("data:") or not separator or encoding != "base64":
        raise ValueError("请直接提交图像内容")
    return media_type, decode_image(media_type, encoded, max_mib=NOTE_IMAGE_MAX_MIB)


def image_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
