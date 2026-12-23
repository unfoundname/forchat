"""RetryProvider：包装任意 Provider，只对**瞬时错误**重试。

两条铁律：

1. **业务失败不重试**：worker 判 failed 的不该重来（会重复副作用）；
2. **已经开始输出就不重试**：分片一旦吐给运行时，重来会导致内容重复。

默认只重试超时 / 连接 / 限流 / 5xx。次数与退避可配。
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Iterator


def transient_errors() -> tuple[type[BaseException], ...]:
    try:
        from openai import (  # 延迟 import：没有 SDK 也能用假 provider
            APIConnectionError,
            APITimeoutError,
            InternalServerError,
            RateLimitError,
        )
    except ImportError:
        return (TimeoutError, ConnectionError)
    return (APITimeoutError, APIConnectionError, RateLimitError, InternalServerError)


class RetryProvider:
    name = "retry"

    def __init__(
        self,
        inner: Any,
        attempts: int = 2,
        backoff: float = 0.5,
        transient: tuple[type[BaseException], ...] | None = None,
    ) -> None:
        self.inner = inner
        self.attempts = max(1, int(attempts))
        self.backoff = max(0.0, float(backoff))
        self.transient = tuple(transient) if transient else transient_errors()

    @property
    def default_model(self) -> str:
        return getattr(self.inner, "default_model", "fake")

    def context_window(self, model: str = "") -> int | None:
        resolver = getattr(self.inner, "context_window", None)
        return resolver(model) if callable(resolver) else None

    def request_size(self, model, messages, tools):
        estimate = getattr(self.inner, "request_size", None)
        return estimate(model, messages, tools) if callable(estimate) else None

    def stream(
        self, model: str, messages: list[dict[str, Any]], tools: list[dict] | None = None
    ) -> Iterator[dict[str, Any]]:
        yield from retry_stream(lambda: self.inner.stream(model, messages, tools),
                                self.attempts, self.backoff, self.transient)


def retry_stream(
    open_stream: Callable[[], Iterator[dict]], attempts: int, backoff: float,
    transient: tuple[type[BaseException], ...],
) -> Iterator[dict]:
    """Retry transport failures only until the first frame has been handed off."""
    for attempt in range(1, attempts + 1):
        started = False
        try:
            for chunk in open_stream():
                started = True
                yield chunk
            return
        except transient:
            if started or attempt == attempts:
                raise
            if backoff:
                time.sleep(backoff * 2 ** (attempt - 1))
