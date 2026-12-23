"""Adapt stateless OpenAI Responses items to the existing Worker stream."""

from __future__ import annotations

import json

OPENAI_MODELS = ("gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.3-astra", "gpt-4.1")
# Provider capabilities, not request defaults. See developers.openai.com/api/docs/models.
MODEL_WINDOWS = {name: (1_050_000, 128_000) for name in OPENAI_MODELS if name.startswith("gpt-6")}
MODEL_WINDOWS["gpt-4.1"] = (1_047_576, 32_768)


def metered_request_size(model, messages, tools, limit):
    """Conservative text estimate for admission. Images need the full input allowance."""
    if model not in MODEL_WINDOWS or not model.startswith("gpt-6"):
        return None
    window, native = MODEL_WINDOWS[model]
    size = window - native
    if not any(isinstance(m.get("content"), list) and any(
        p.get("type") == "image_url" for p in m["content"]) for m in messages):
        payload = response_request(model, messages, tools, limit)
        size = min(size, len(json.dumps(payload, ensure_ascii=True)))
    return size, min(native, limit) if limit else native


def _content(body):
    if isinstance(body, str):
        return body
    if body is None:
        return ""
    result = []
    for part in body:
        if part.get("type") == "text":
            result.append({"type": "input_text", "text": part["text"]})
        elif part.get("type") == "image_url":
            image = part["image_url"]
            if isinstance(image, str):
                image = {"url": image}
            result.append({"type": "input_image", "image_url": image["url"], "detail": image.get("detail", "auto")})
        else:
            raise ValueError("无法转换此消息内容类型")
    return result


def _items(messages):
    # Replay exactly the visible, possibly compressed history. A remote
    # previous_response_id could silently restore discarded tool outputs.
    for message in messages:
        role = message["role"]
        body = _content(message.get("content"))
        if role == "tool":
            yield {"type": "function_call_output", "call_id": message["tool_call_id"], "output": body}
            continue
        if body or role != "assistant":
            yield {"role": role, "content": body}
        for call in message.get("tool_calls") or ():
            function = call["function"]
            yield {
                "type": "function_call", "call_id": call["id"],
                "name": function["name"], "arguments": function["arguments"],
            }


def _usage(usage):
    return {
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
        "prompt_tokens_details": usage.get("input_tokens_details") or {},
        "completion_tokens_details": usage.get("output_tokens_details") or {},
    }


def _final(response):
    status = response.get("status")
    if status == "incomplete" and (response.get("incomplete_details") or {}).get("reason") == "max_output_tokens":
        return {}, "length"
    if status != "completed":
        raise RuntimeError("OpenAI Responses 请求未完整返回")
    # Only the completed response is authoritative. Argument deltas can be
    # interleaved, repeated in done events, or interrupted mid-JSON.
    calls: list[dict] = []
    for item in response.get("output", ()):
        if item["type"] != "function_call":
            continue
        calls.append({
            "index": len(calls), "type": "function", "id": item["call_id"],
            "function": {"name": item["name"], "arguments": item["arguments"]},
        })
    return ({"tool_calls": calls}, "tool_calls") if calls else ({}, "stop")


def response_request(model, messages, tools, max_tokens):
    request = dict(model=model, input=list(_items(messages)), store=False)
    if max_tokens is not None:
        request["max_output_tokens"] = max_tokens
    request["service_tier"] = "default"
    request["prompt_cache_options"] = {"mode": "implicit", "ttl": "30m"}
    if tools:
        # Preserve the optional fields of the same tool schemas used by other providers.
        request["tools"] = [{"type": "function", "strict": False, **tool["function"]} for tool in tools]
        request["tool_choice"] = "auto"
    return request


def responses_stream(client, model, messages, tools, max_tokens):
    request = response_request(model, messages, tools, max_tokens)
    stream = client.responses.create(**request, stream=True)
    yield from response_chunks(stream)


class ResponseDisconnected(ConnectionError, RuntimeError):
    """The transport ended before a complete, executable turn was received."""


class ResponseRejected(RuntimeError):
    """A terminal response error. Only explicit refusals before work release the hold."""

    not_submitted = False


class ResponseThrottled(ResponseRejected):
    """Back off this request separately from offline connection recovery."""


_THROTTLED = {"rate_limit_exceeded", "rate_limit_error"}
_REQUEST_REFUSED = {
    "invalid_request_error", "invalid_api_key", "authentication_error", "permission_denied",
    "insufficient_quota", "context_length_exceeded", "model_not_found", "unsupported_parameter",
}
RETRY_CONNECTION = {"server_error", "overloaded", "connection_closed", "websocket_connection_limit_reached"}
FAILURES = {"response.failed", "error", "response.cancelled"}


def failure_code(event):
    error = event.get("error") or (event.get("response") or {}).get("error") or event
    if not isinstance(error, dict):
        return "unknown"
    return str(error.get("code") or error.get("type") or "unknown")


def _failed_chunks(event, started):
    ambiguous = event.get("_ambiguous")
    code = failure_code(event)
    raw = (event.get("response") or {}).get("usage") or event.get("usage")
    if not ambiguous and isinstance(raw, dict):
        usage = _usage(raw)
        if all(type(usage[k]) is int and usage[k] >= 0 for k in ("prompt_tokens", "completion_tokens")):
            if "incremental" in event:
                usage.update(transport="websocket", incremental=event["incremental"])
            yield {"choices": [], "usage": usage}
    if code in RETRY_CONNECTION:
        raise ResponseDisconnected("OpenAI 服务暂时不可用")
    error = ResponseThrottled if code in _THROTTLED else ResponseRejected
    rejection = error("OpenAI 拒绝当前请求：" + (code if code.isidentifier() else "unknown")[:80])
    if (event["type"] == "error" and not started and not ambiguous and not raw
            and code in _REQUEST_REFUSED | _THROTTLED):
        rejection.not_submitted = True
    raise rejection


def response_chunks(stream):
    started = False
    try:
        for frame in stream:
            event = frame if isinstance(frame, dict) else frame.model_dump(exclude_none=True)
            kind = event["type"]
            if kind in ("response.output_text.delta", "response.refusal.delta"):
                text = event["delta"]
                yield {"choices": [{"delta": {"content": text}}]}
            elif kind in ("response.completed", "response.incomplete"):
                response = event["response"]
                delta, finish = _final(response)
                chunk: dict = {"choices": [{"delta": delta, "finish_reason": finish}]}
                if response.get("usage"):
                    chunk["usage"] = _usage(response["usage"])
                    if "incremental" in event:
                        chunk["usage"].update(transport="websocket", incremental=event["incremental"])
                yield chunk
                return
            elif kind in FAILURES:
                yield from _failed_chunks(event, started)
            started = True
    finally:
        if close := getattr(stream, "close", None):
            close()
    raise ResponseDisconnected("OpenAI Responses 流缺少结束事件")
