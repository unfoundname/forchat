"""DeepSeek Provider：全项目唯一使用 openai SDK 的地方。

只做一件事：把 SDK 的流式 chunk 转成普通 dict（与假 provider 同形），
所以运行时、测试、演示都不需要知道 SDK 的存在。
"""
from __future__ import annotations

import os
from typing import Any, Iterator

from ..model_actions import output_options
from .response_socket import ResponseSocket
from .responses import MODEL_WINDOWS, ResponseRejected, metered_request_size, responses_stream

DEFAULT_MODEL = "deepseek-flash"
DEFAULT_CONTEXT_WINDOW = 1_048_576


class DeepSeekProvider:
    name = "deepseek"
    default_model = DEFAULT_MODEL

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        thinking: bool = True,
        request_timeout: float | None = None,
        max_tokens: int | None = None,
        protocol: str = "deepseek",
    ) -> None:
        inherited_key = (os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("FORCHAT_API_KEY")
                         if protocol == "deepseek" else None)
        self.api_key = api_key or inherited_key
        # OpenAI 兼容端点：换 FORCHAT_BASE_URL + FORCHAT_MODEL 即可接别的 provider
        self.base_url = base_url or os.environ.get("FORCHAT_BASE_URL") or "https://api.deepseek.com"
        self.name = protocol
        self.thinking = thinking
        # 单次请求超时：默认 180s。600s 那种长挂会让整个运行卡死且看不出原因。
        self.request_timeout = request_timeout or float(os.environ.get("FORCHAT_REQUEST_TIMEOUT", 240))
        configured = os.environ.get("FORCHAT_MAX_TOKENS")
        self.max_tokens = (int(configured) if configured else None) if max_tokens is None else max_tokens
        if self.max_tokens is not None and (type(self.max_tokens) is not int or self.max_tokens < 1):
            raise ValueError("显式请求输出上限应为正整数，使用模型默认值请省略")
        self._client: Any = None
        self._socket: ResponseSocket | None = None

    def close(self) -> None:
        if self._socket:
            self._socket.close()
        client, self._client = self._client, None
        if client is not None:
            client.close()

    def socket_for(self, model):
        if self.name != "openai" or not model.startswith("gpt-6") or self.base_url.rstrip("/") != "https://api.openai.com/v1":
            return None
        if self._socket is None:
            self._socket = ResponseSocket(self._connect, self.max_tokens)
        return self._socket

    def _connect(self):
        from importlib.util import find_spec

        if find_spec("websockets") is None and self._client is None:
            raise ImportError("OpenAI WebSocket support needs websockets")
        return self._client_or_raise().responses.connect(
            max_retries=0, websocket_connection_options={"open_timeout": 12, "close_timeout": 2,
                                                        "ping_interval": 20, "ping_timeout": 20, "max_size": 16777216},
        )

    def _client_or_raise(self) -> Any:
        if self._client is None:
            if not self.api_key:
                variable = "OPENAI_API_KEY" if self.name == "openai" else "DEEPSEEK_API_KEY"
                raise RuntimeError(f"请先设置环境变量 {variable}")
            try:
                from openai import OpenAI  # 延迟 import：没有 SDK 也能跑假 provider
            except ImportError as exc:
                raise RuntimeError("缺少 openai SDK：pip install openai") from exc
            self._client = OpenAI(
                api_key=self.api_key, base_url=self.base_url, timeout=self.request_timeout,
                **({"max_retries": 0} if self.name == "openai" else {}),
            )
        return self._client

    def context_window(self, model: str = "") -> int:
        if self.name == "openai" and model in MODEL_WINDOWS:
            return MODEL_WINDOWS[model][0]
        return DEFAULT_CONTEXT_WINDOW

    def request_size(self, model, messages, tools):
        if self.name == "openai":
            return metered_request_size(model, messages, tools, self.max_tokens)
        return None

    def stream(
        self, model: str, messages: list[dict[str, Any]], tools: list[dict] | None = None
    ) -> Iterator[dict[str, Any]]:
        kwargs: dict[str, Any] = {
            "model": model if model not in ("", "fake") else DEFAULT_MODEL,
            "messages": (messages if self.name == "deepseek" else
                         [{k: v for k, v in message.items() if k != "reasoning_content"} for message in messages]),
            "stream": True,
            # 让服务端在最后一帧带 usage，否则预算只能靠字符数估算
            "stream_options": {"include_usage": True},
        }
        options = output_options.get()
        maximum = options.limit(self.max_tokens)
        if maximum is not None:
            kwargs["max_completion_tokens" if self.name == "openai" else "max_tokens"] = maximum
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if self.thinking and self.name == "deepseek":
            direct = options.direct_retry and kwargs["model"] == DEFAULT_MODEL
            kwargs["extra_body"] = {"thinking": {"type": "disabled" if direct else "enabled"}}

        try:
            if self.name == "openai" and model.startswith("gpt-6"):
                yield from responses_stream(self._client_or_raise(), model, messages, tools, maximum)
                return
            stream = self._client_or_raise().chat.completions.create(**kwargs)
            for chunk in stream:
                yield chunk.model_dump(exclude_none=True)
        except Exception as exc:
            if getattr(exc, "status_code", None) in (401, 403):
                rejection = ResponseRejected(f"{self.name} 未授权当前请求，请检查 API Key 和模型权限")
                rejection.not_submitted = True
                raise rejection from None
            if self.api_key and self.api_key in str(exc):
                raise RuntimeError(f"{self.name} 请求失败，服务端返回了含凭据的诊断") from None
            raise
