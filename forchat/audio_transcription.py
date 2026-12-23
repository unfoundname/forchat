"""Transcribe a recording using only the speech provider selected in local settings."""
from __future__ import annotations

import json
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from .chat_providers import get_chat_provider
from .session_attachments import MAX_MEDIA_MIB, decode_recording
from .session_request import preference_request, reject_mutation_request, session_browser_request

_MAX_BODY = ((MAX_MEDIA_MIB * 1024 * 1024 + 2) // 3) * 4 + 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        return None


def _transcribe(provider: dict, model: str, audio: bytes) -> str:
    boundary = uuid4().hex
    start = (f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n'
             f'{model}\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; '
             'filename="recording.webm"\r\nContent-Type: audio/webm\r\n\r\n').encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}", "Accept": "application/json"}
    if provider.get("api_key"):
        headers["Authorization"] = "Bearer " + provider["api_key"]
    endpoint = provider["base_url"].rstrip("/") + "/audio/transcriptions"
    request = Request(endpoint, data=start + audio + f"\r\n--{boundary}--\r\n".encode(), headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=120) as response:
            result = json.loads(response.read(1024 * 1024))
    except HTTPError as exc:
        exc.close()
        raise RuntimeError(f"语音供应商返回 HTTP {exc.code}。请检查转写模型、密钥和额度。") from None
    except (OSError, URLError, HTTPException, ValueError) as exc:
        raise RuntimeError("语音供应商不可达或返回了无效内容。") from exc
    text = result.get("text") if isinstance(result, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("未识别到文字，请重新录音。")
    return text.strip()


def transcription_post(handler: Any, settings: Any) -> None:
    if not session_browser_request(handler):
        reject_mutation_request(handler, 403, "跨站请求不能使用语音转写", maximum=_MAX_BODY)
        return
    try:
        payload = preference_request(handler, "录音请求大小或格式无效", maximum=_MAX_BODY)
        if set(payload) != {"data"}:
            raise ValueError("请求只需包含录音 data")
        config = settings.data
        selected = config.get("transcription_provider_id")
        model = config.get("transcription_model")
        if not selected or not model:
            raise ValueError("请先在设置中选择语音供应商和转写模型。")
        provider = get_chat_provider(config, selected)
        if not provider.get("base_url"):
            raise ValueError("请先在设置中填写语音供应商的 API 地址。")
        if selected == "openai" and not provider.get("api_key"):
            raise ValueError("请先在设置中填写 OpenAI 的 API Key。")
        audio = decode_recording(payload["data"])
        text = _transcribe(provider, model, audio)
    except ValueError as exc:
        handler._json(400, {"error": str(exc)[:240]})
        return
    except RuntimeError as exc:
        handler._json(502, {"error": str(exc)})
        return
    handler._json(200, {"text": text})
