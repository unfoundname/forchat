"""可选：把模型请求放进子进程，换真正的硬中断（kill 子进程）。

为什么只做到"请求级"：worker 的执行循环、工具调用、快照都在父进程；真正会无限挂住的
是模型网络请求（流式读取）。把这个调用放进子进程，父进程就能在 stop/超时时直接 kill，
不会留下卡死的线程。

子进程协议（stdin 一行 JSON，stdout 每行一个 JSON）：
    请求：{"model": "...", "messages": [...], "tools": [...]}
    输出：{"chunk": {...}} / {"error": "..."} / {"done": true}

子进程的 provider 由环境变量选择：
    FORCHAT_STREAM_CHILD_SCRIPT=<json 文件>   离线脚本模式（测试用）
    否则用 DeepSeekProvider（需要 DEEPSEEK_API_KEY）
"""
from __future__ import annotations

import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Iterator

from .model_actions import OutputOptions, output_options
from .primitives.runtime_errors import (
    IncompleteConnectionLost,
    IncompleteModelStream,
    ModelConnectionLost,
    RetryableIncompleteModelStream,
    RetryableModelStreamError,
)
from .primitives.runtime_errors import ModelStreamError as StreamKilled
from .providers.response_socket import (
    HandshakeLost,
    SocketUnavailable,
)
from .providers.responses import ResponseDisconnected, ResponseRejected, ResponseThrottled
from .providers.retry import retry_stream, transient_errors


class _RetryableStreamError(RetryableModelStreamError):
    """A transient transport failure that occurred before any output."""


def _has_progress(chunk: dict) -> bool:
    if chunk.get("usage"):
        return True
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        if choice.get("finish_reason") or delta.get("content") or delta.get("reasoning_content"):
            return True
        for call in delta.get("tool_calls") or []:
            function = call.get("function") or {}
            if call.get("id") or function.get("name") or function.get("arguments"):
                return True
    return False


class ProcessStreamFactory:
    """每次 stream 调用起一个子进程；cancel 或超时就 kill。"""

    def __init__(self, model: str, python: str | None = None, chunk_timeout: float | None = None,
                 *, attempts: int = 1):
        self.model = model
        self.protocol = "deepseek"
        self.socket = None
        self.python = python or sys.executable
        self.chunk_timeout = (float(os.environ.get("FORCHAT_CHUNK_TIMEOUT", "300"))
                              if chunk_timeout is None else chunk_timeout)
        if not math.isfinite(self.chunk_timeout) or self.chunk_timeout <= 0:
            raise ValueError("FORCHAT_CHUNK_TIMEOUT must be a positive finite number")
        self.attempts = max(1, attempts)
        # Match the direct provider, which binds its connection settings for one run.
        self._provider_env = {key: os.environ.get(key) for key in (
            "DEEPSEEK_API_KEY", "FORCHAT_API_KEY", "FORCHAT_BASE_URL",
            "FORCHAT_REQUEST_TIMEOUT", "FORCHAT_MAX_TOKENS",
        )}

    def bind_provider(self, provider):
        """Pin a validated host endpoint and credential for this child stream only."""
        self.protocol = provider.name
        if callable(open_socket := getattr(provider, "socket_for", None)):
            self.socket = open_socket(self.model)
        self._provider_env.update(FORCHAT_BASE_URL=provider.base_url,
                                  DEEPSEEK_API_KEY=provider.api_key, FORCHAT_API_KEY=None, OPENAI_API_KEY=None)

    def __call__(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        cancel: threading.Event | None = None,
    ) -> Iterator[dict[str, Any]]:
        if self.socket is not None:
            try:
                emitted = False
                for chunk in self.socket.stream(self.model, messages, tools, cancel, self.chunk_timeout):
                    emitted |= bool(chunk.get("choices"))
                    yield chunk
                return
            except SocketUnavailable:
                # Fallback is allowed only if the handshake failed before a request.
                self.socket = None
            except ResponseDisconnected as exc:
                kind = IncompleteConnectionLost if emitted else ModelConnectionLost
                error = kind(str(exc))
                error.not_submitted = isinstance(exc, HandshakeLost)
                raise error from None
            except (InterruptedError, ResponseRejected) as exc:
                error = (_RetryableStreamError if isinstance(exc, ResponseThrottled) and not emitted else StreamKilled)(str(exc))
                error.not_submitted = getattr(exc, "not_submitted", False)
                raise error from None
        request = json.dumps(
            {"model": self.model, "protocol": self.protocol, "messages": messages, "tools": tools or [],
             **output_options.get()._asdict(),
             "watch_owner": sys.platform != "win32"},
            ensure_ascii=False,
            default=str,
        )
        # With a metered Responses route each retry returns through Worker
        # admission. Other HTTP transports keep their pre-output retry policy.
        attempts = 1 if self.protocol == "openai" and self.model.startswith("gpt-6") else self.attempts
        yield from retry_stream(lambda: self._attempt(request, cancel), attempts, .5,
                                (_RetryableStreamError, ModelConnectionLost))

    def _attempt(self, request: str, cancel: threading.Event | None) -> Iterator[dict]:
        if cancel is not None and cancel.is_set():
            raise StreamKilled("cancelled")
        from .memory_job import close, create_owned_job

        owner_job = create_owned_job() if sys.platform == "win32" else None
        try:
            yield from self._request(request, cancel, owner_job)
        finally:
            if owner_job is not None:
                close(owner_job)

    def _request(self, request: str, cancel: threading.Event | None, owner_job) -> Iterator[dict]:
        from forchat import exec as exec_mod

        root = str(Path(__file__).resolve().parent.parent)
        argv = ([self.python, "--stream-child"] if getattr(sys, "frozen", False)
                else [self.python, "-m", "forchat.stream_child"])
        # An unpackaged desktop can supply its model SDK outside site-packages.
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(dict.fromkeys(
            [root, *(path for path in sys.path if path and os.path.isabs(path))])))
        for key, value in self._provider_env.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        proc = exec_mod.spawn(
            argv, cwd=root, run_job=owner_job,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            scrub=False,
        )
        assert proc.stdin and proc.stdout
        lines: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            try:
                proc.stdin.write(request + "\n")
                proc.stdin.flush()
                for line in proc.stdout:
                    lines.put(line)
            except (OSError, ValueError):
                pass
            finally:
                lines.put(None)

        reader = threading.Thread(target=_reader, daemon=True)
        started = False
        ended = False
        deadline = time.monotonic() + self.chunk_timeout
        try:
            reader.start()
            while True:
                if cancel is not None and cancel.is_set():
                    raise StreamKilled("cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    error = IncompleteConnectionLost if started else ModelConnectionLost
                    raise error(f"no model progress for {self.chunk_timeout:g}s (chunk timeout)")
                try:
                    line = lines.get(timeout=min(0.2, remaining))
                except queue.Empty:
                    continue
                if line is None:
                    ended = True
                    with suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=.5)
                    error = RetryableIncompleteModelStream if started else _RetryableStreamError
                    raise error(f"model request process exited before the done frame (exit code: {proc.poll()})")
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.get("error"):
                    if started:
                        error = RetryableIncompleteModelStream if payload.get("retryable") else IncompleteModelStream
                        raise error(str(payload["error"]))
                    error = _RetryableStreamError if payload.get("retryable") else StreamKilled
                    failure = error(str(payload["error"]))
                    failure.not_submitted = payload.get("not_submitted") is True
                    raise failure
                if payload.get("done"):
                    ended = True
                    return
                chunk = payload.get("chunk")
                if isinstance(chunk, dict) and _has_progress(chunk):
                    started = True
                    yield chunk
                    # Do not charge time spent consuming the previous frame.
                    deadline = time.monotonic() + self.chunk_timeout
        finally:
            if ended:
                try:
                    proc.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    pass
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if reader.ident is not None:
                reader.join()
            with suppress(OSError):
                proc.stdin.close()
            proc.stdout.close()


def child_main() -> int:
    """子进程入口：读一行请求，流式输出 chunk。"""
    from .provider_selection import model_binding

    raw = sys.stdin.readline()
    try:
        request = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(json.dumps({"error": f"bad request: {exc}"}), flush=True)
        return 2

    if request.get("watch_owner") and sys.platform != "win32":
        # This pipe is held open throughout the request. The OS closes it even on SIGKILL.
        def watch_owner() -> None:
            os.read(0, 1)
            os._exit(1)

        threading.Thread(target=watch_owner, daemon=True).start()

    script_path = os.environ.get("FORCHAT_STREAM_CHILD_SCRIPT")
    try:
        if script_path:
            chunks = json.loads(Path(script_path).read_text(encoding="utf-8"))
            provider = None
        else:
            provider = model_binding({"api_key": os.environ.get("DEEPSEEK_API_KEY"),
                                      "base_url": os.environ.get("FORCHAT_BASE_URL"),
                                      "id": request.get("protocol", "deepseek")}, attempts=1)
            chunks = None
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), flush=True)
        return 2

    if provider is None:
        for chunk in chunks or []:
            if isinstance(chunk, dict) and "sleep" in chunk:
                import time

                time.sleep(float(chunk["sleep"]))
                continue
            print(json.dumps({"chunk": chunk}, ensure_ascii=False, default=str), flush=True)
        print(json.dumps({"done": True}), flush=True)
        return 0

    finished = False
    token = output_options.set(OutputOptions(direct_retry=request.get("direct_retry") is True,
                                            max_output_tokens=request.get("max_output_tokens")))
    try:
        for chunk in provider.stream(request.get("model", "deepseek-chat"),
                                     request.get("messages") or [],
                                     request.get("tools") or None):
            finished |= any(choice.get("finish_reason") for choice in chunk.get("choices") or [])
            print(json.dumps({"chunk": chunk}, ensure_ascii=False, default=str), flush=True)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}",
                          "not_submitted": (getattr(exc, "not_submitted", False) is True or
                                            getattr(exc, "status_code", None) in (400,401,402,403,404,422,429)),
                          "retryable": (isinstance(exc, (*transient_errors(), ResponseDisconnected, ResponseThrottled))
                                        and getattr(exc, "code", None) != "insufficient_quota")}), flush=True)
        return 1
    finally:
        output_options.reset(token)
    if not finished:
        print(json.dumps({"error": "model stream ended without a finish reason", "retryable": True}), flush=True)
        return 1
    print(json.dumps({"done": True}), flush=True)
    return 0
