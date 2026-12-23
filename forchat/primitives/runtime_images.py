"""Image artifact conversion shared by worker execution."""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
from pathlib import Path

from ..atomic_file import native_child, native_path, read_regular_file
from ..check_evidence import relative_check_path

REFERENCE_MARKER = "@@REFERENCE_IMAGE@@"
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
               ".gif": "image/gif", ".png": "image/png"}
REFERENCE_LABEL = "（固定参考图 "
CAPTURE_LABEL = "（截图 "


def vision_enabled():
    return os.environ.get("FORCHAT_VISION", "1") == "1"


def normalize_image_result(result: str) -> str:
    """视觉未开启时，把截图标记换成可读文本，别把裸标记喂给模型。"""
    if "@@IMAGE:" not in result or vision_enabled():
        return result
    return re.sub(
        r"@@IMAGE:(.+?)@@",
        lambda match: f"图片文件：{match[1]}（视觉未开启，设 FORCHAT_VISION=1 让模型看到图片）",
        result,
    ).replace(REFERENCE_MARKER, "")


def has_image(message: dict) -> bool:
    content = message.get("content")
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "image_url" for part in content
    )


def is_reference(message: dict) -> bool:
    return has_image(message) and any(
        isinstance(part, dict) and part.get("type") == "text"
        and str(part.get("text", "")).startswith(REFERENCE_LABEL)
        for part in message["content"]
    )


PIN_NOTICE = "固定此前已附的参考图，图像指纹 "


def image_urls(message: dict) -> tuple[str, ...]:
    return tuple(part["image_url"]["url"] for part in message["content"]
                 if isinstance(part, dict) and part.get("type") == "image_url")


def image_fingerprint(urls: tuple[str, ...]) -> str:
    return hashlib.sha256("\0".join(urls).encode()).hexdigest()


def _promotions(messages):
    return {body[len(PIN_NOTICE):] for m in messages
            if isinstance(body := m.get("content"), str) and body.startswith(PIN_NOTICE)}


def promote_references(messages):
    promoted = _promotions(messages)
    if promoted:
        for m in messages:
            if has_image(m) and not is_reference(m) and image_fingerprint(image_urls(m)) in promoted:
                m["content"] = [{"type": "text", "text": REFERENCE_LABEL + "已固定）"}, *m["content"]]


def pinned_images(messages, worker):
    """Keep references, the latest candidate and the active assignment's evidence live."""
    required = {f"{CAPTURE_LABEL}{Path(c['required_image']).name}）"
                for c in (getattr(worker, "dispatch_preflight", None) or {}).get("acceptance_cases", [])
                if c.get("required_image")}
    promoted = _promotions(messages)
    pinned, latest, named = set(), None, {}
    for i, message in enumerate(messages):
        if not has_image(message):
            continue
        if is_reference(message) or (promoted and image_fingerprint(image_urls(message)) in promoted):
            pinned.add(i)
            continue
        latest = i
        for part in message["content"]:
            if part.get("type") == "text" and part.get("text") in required:
                named[part["text"]] = i
    if latest is not None:
        pinned.add(latest)
    return pinned.union(named.values())


def attached_captures(messages, group):
    """Only images produced by image_message immediately after this batch of tool results."""
    if not group.calls:
        return
    for i in range(group.stop, len(messages)):
        message = messages[i]
        if message.get("role") != "user" or not has_image(message):
            break
        parts = message["content"]
        if (len(parts) != 2 or parts[0].get("type") != "text" or parts[1].get("type") != "image_url"
                or not str(parts[0].get("text", "")).startswith((CAPTURE_LABEL, REFERENCE_LABEL))):
            break
        yield i


def validate_image_path(value, *, seen=None):
    if (not relative_check_path(value) or ":" in value or "\\" in value
            or Path(value).parts[:1] != (".screenshots",) or ".worktrees" in Path(value).parts
            or Path(value).as_posix() != value or Path(value).suffix.lower() != ".png"):
        raise ValueError("required_image 须为本工作树 .screenshots/ 内的相对 PNG 路径")
    if seen is not None:
        if Path(value) in seen:
            raise ValueError("不同界面状态须分别指定 required_image 路径")
        seen.add(Path(value))


def image_markers(tool, result):
    if tool in {"run_code", "compress"} or "@@IMAGE:" not in result:
        return ()
    if tool == "browser" and result.startswith("元素 "):
        return (result,)
    if tool not in ("page_interact", "browser"):
        return (result,)
    # The first line includes arbitrary page text. Only host-appended image
    # markers can request a file read, never text returned by the page.
    head, _, suffix = result.partition("\n")
    if not head.startswith("{"):
        return ()
    return tuple(line for line in suffix.split("\n") if line.endswith("@@") and "@@IMAGE:" in line)


def append_image_evidence(messages: list[dict], images: list[dict]) -> None:
    """Keep the API prefix append-only between actual compactions."""
    if not images or int(os.environ.get("FORCHAT_MAX_IMAGES", "12")) <= 0:
        return
    seen: dict[tuple[str, ...], bool] = {}
    notices = set()
    for message in messages:
        if has_image(message):
            urls = image_urls(message)
            seen[urls] = seen.get(urls, False) or is_reference(message)
        elif isinstance(body := message.get("content"), str) and body.startswith(PIN_NOTICE):
            notices.add(body)
    for message in images:
        urls = image_urls(message)
        fixed = is_reference(message)
        if urls not in seen:
            messages.append(message)
            seen[urls] = fixed
        elif fixed and not seen[urls]:
            notice = PIN_NOTICE + image_fingerprint(urls)
            if notice not in notices:
                messages.append({"role": "user", "content": notice})
                notices.add(notice)
            seen[urls] = True


def vision_image_part(mime: str, data: bytes, *, preview_edge: int | None = None) -> dict:
    # Scale large images to dimensions accepted by vision providers.
    if preview_edge or len(data) > 1_500_000:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as original:
                edge = preview_edge or 1600
                if max(original.size) > edge or len(data) > 1_500_000:
                    image = original.convert("RGB")
                    image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                    buffer = io.BytesIO()
                    image.save(buffer, format="JPEG", quality=85)
                    data = buffer.getvalue()
                    mime = "image/jpeg"
        except Exception:                      # noqa: BLE001 - 缩图失败就发原图
            pass
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


def image_message(result: str) -> dict | None:
    """把 @@IMAGE:path@@ 工具回执转成多模态 user 消息（OpenAI image_url 格式）。"""
    from ..isolation import bound_workspace, host_paths_allowed
    if not vision_enabled() or "@@IMAGE:" not in result:
        return None
    match = re.search(r"@@IMAGE:(.+?)@@", result)
    if not match:
        return None
    path = Path(match.group(1))
    workspace = bound_workspace()
    if workspace is not None and not host_paths_allowed():
        path = workspace / path
        try:
            if native_child(workspace.resolve(),path) is None:
                return None
            data = read_regular_file(path, 32 * 1024 * 1024)
        except (OSError, RuntimeError, ValueError):
            return None
        if data is None:
            return None
    elif Path(native_path(path)).is_file():
        data = Path(native_path(path)).read_bytes()
    else:
        return None
    mime = IMAGE_TYPES.get(path.suffix.lower(), "image/png")
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": (
                f"{REFERENCE_LABEL if REFERENCE_MARKER in result else CAPTURE_LABEL}{path.name}）"
            )},
            vision_image_part(mime, data, preview_edge=1280),
        ],
    }


def read_operation(template, args):
    if "read_image" in template.tools and ("read" not in template.tools or args.get("reference")
            or Path(str(args.get("path", ""))).suffix.lower() in IMAGE_TYPES):
        return "read_image"
    return "read"
