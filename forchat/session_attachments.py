"""Validation and storage paths for discussion attachments."""
from __future__ import annotations

import base64
import io
import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import unquote

from PIL import Image

from .memory_store import contains_memory_credential
from .project_input import excluded_input_name
from .secrets_runtime import redact_secrets
from .session_audio import verify_recording


MAX_ATTACHMENTS = 10
MAX_TEXT_CHARS = 2_000_000
MAX_MEDIA_MIB = 10
MAX_TOTAL_MEDIA_BYTES = 20 * 1024 * 1024
MAX_MESSAGE_BODY = 48 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000

IMAGE_FORMATS = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
    "image/gif": "GIF",
}
ATTACHMENT_ID = re.compile(r"a-[0-9a-f]{32}")
ATTACHMENT_LABELS = {"text": "文本", "image": "图片", "audio": "录音"}
RECORDING_MIME = "audio/webm"
MEDIA_SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
                "image/gif": ".gif", RECORDING_MIME: ".webm"}


@dataclass(frozen=True)
class AttachmentInput:
    kind: str
    name: str
    content: bytes
    media_type: str | None = None


def attachment_path(root: Path, attachment_id: str) -> Path:
    if not ATTACHMENT_ID.fullmatch(attachment_id):
        raise ValueError("附件 ID 无效")
    return root / "attachments" / attachment_id


def attachment_display_name(label: str, kind: str) -> str:
    # Older clients could submit a local path or a URL in the filename field.
    fallback = ATTACHMENT_LABELS.get(kind, "文件") + "附件"
    while "%" in label:
        decoded = unquote(label)
        if label == decoded:
            break
        label = decoded
    if label.lstrip().casefold().startswith(("data:", "blob:")):
        return fallback
    name = PureWindowsPath(label.partition("?")[0].partition("#")[0]).name
    name = "".join(c for c in name if c.isprintable()).strip()
    if (not name or name in (".", "..") or excluded_input_name(name)
            or contains_memory_credential(name) or redact_secrets(name) != name):
        return fallback
    return name[:96]


def parse_attachments(raw: Any) -> list[AttachmentInput]:
    if not isinstance(raw, list) or len(raw) > MAX_ATTACHMENTS:
        raise ValueError("一条消息最多可以发送 10 个附件")
    attachments = []
    media_bytes = 0
    text_length = 0
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("附件格式无效")
        kind = item.get("kind")
        label = item.get("name")
        if not isinstance(label, str) or not label.strip() or len(label) > 256:
            raise ValueError("附件名无效")
        name = label.strip()
        name.encode("utf-8")
        if kind == "text":
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("文本附件为空")
            text_length += len(text)
            if text_length > MAX_TEXT_CHARS:
                raise ValueError("一条消息的文本附件总长度不能超过 200 万字符")
            attachments.append(AttachmentInput(kind, name, text.encode("utf-8")))
        elif kind in ("image", "audio"):
            media_type = item.get("media_type")
            if kind == "audio":
                if media_type != RECORDING_MIME:
                    raise ValueError("录音附件需为 WebM/Opus 音频")
                content = decode_recording(item.get("data"))
            else:
                content = decode_image(media_type, item.get("data"), max_mib=MAX_MEDIA_MIB)
            media_bytes += len(content)
            if media_bytes > MAX_TOTAL_MEDIA_BYTES:
                raise ValueError("一条消息的图片和录音总大小不能超过 20 MiB")
            attachments.append(AttachmentInput(kind, name, content, media_type))
        else:
            raise ValueError("附件类型无效")
    return attachments


def decode_recording(encoded: Any) -> bytes:
    content = _decode_base64(encoded, MAX_MEDIA_MIB, "录音")
    verify_recording(content)
    return content


def decode_image(media_type: Any, encoded: Any, *, max_mib: int) -> bytes:
    if not isinstance(media_type, str) or media_type not in IMAGE_FORMATS:
        raise ValueError("图片附件只支持 PNG、JPEG、WebP 和 GIF")
    content = _decode_base64(encoded, max_mib, "图片")
    verify_image(content, media_type)
    return content


def _decode_base64(encoded: Any, max_mib: int, label: str) -> bytes:
    limit = max_mib * 1024 * 1024
    if not isinstance(encoded, str) or len(encoded) > ((limit + 2) // 3) * 4:
        raise ValueError(f"单个{label}附件不能超过 {max_mib} MiB")
    try:
        content = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError(f"{label}附件编码无效") from exc
    if len(content) > limit:
        raise ValueError(f"单个{label}附件不能超过 {max_mib} MiB")
    return content


def verify_image(content: bytes, media_type: str) -> None:
    expected_format = IMAGE_FORMATS.get(media_type)
    if expected_format is None:
        raise ValueError("图片附件只支持 PNG、JPEG、WebP 和 GIF")
    try:
        with Image.open(io.BytesIO(content), formats=[expected_format]) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("图片像素过多")
            image.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("图片内容与类型不匹配或文件已损坏") from exc
