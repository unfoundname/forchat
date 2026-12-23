"""One Responses connection per bound model route, independent conversation lanes."""

from __future__ import annotations

import hashlib
import json
import queue
import threading
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from uuid import uuid4
from weakref import WeakSet

from ..model_actions import output_options
from .responses import (
    FAILURES,
    RETRY_CONNECTION,
    ResponseDisconnected,
    ResponseRejected,
    ResponseThrottled,
    _final,
    failure_code,
    response_chunks,
    response_request,
)

_lane: ContextVar[dict | None] = ContextVar("response_lane", default=None)


@contextmanager
def conversation():
    token = _lane.set({})
    try:
        yield
    finally:
        _lane.reset(token)


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf8")).digest()


class SocketUnavailable(Exception):
    """Negotiation failed before any generation request was submitted."""


class HandshakeLost(ResponseDisconnected):
    """No request was submitted. Release this request’s reservation."""


class HandshakeDenied(ResponseRejected):
    """The server refused the connection before it could accept a response."""

    not_submitted = True


class _Connection:
    def __init__(self, manager):
        self.manager = manager
        self.ws = manager.__enter__()
        self.id = uuid4().hex
        self.lock = threading.Lock()
        self.queues = {}
        self.ended = False
        self.draining = False
        self.reader = threading.Thread(target=self._read, name="responses-receiver", daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while True:
                packet = json.loads(self.ws.recv_bytes())
                stream_id = packet.get("stream_id")
                if not stream_id:
                    if packet.get("type") in FAILURES:
                        # Preserve a server refusal. An EOF would turn it into an
                        # unbounded retry. Never infer which of several requests
                        # was unbilled from an unaddressed packet.
                        with self.lock:
                            self.draining = True
                            for channel in self.queues.values():
                                channel.put({**packet, "_ambiguous": len(self.queues) > 1})
                        break
                    continue
                with self.lock:
                    if target := self.queues.get(stream_id):
                        target.put(packet)
        except Exception:
            # Never forward credentials, headers or unsolicited server text.
            pass
        finally:
            self.close()

    def close(self):
        with self.lock:
            if self.ended:
                return
            self.ended = True
            for channel in self.queues.values():
                channel.put(None)
            self.queues.clear()
        with suppress(Exception):
            self.manager.__exit__(None, None, None)

    def attach(self, stream_id):
        with self.lock:
            if self.ended or self.draining:
                raise HandshakeLost("OpenAI WebSocket 已断开")
            if stream_id in self.queues:
                raise HandshakeDenied("同一模型通道尚有未完成请求")
            channel = self.queues[stream_id] = queue.Queue()
            return channel

    def detach(self, stream_id, *, retire=False):
        with self.lock:
            self.draining |= retire
            self.queues.pop(stream_id, None)
            close = self.draining and not self.queues
        if close:
            self.close()


def _remember(state, conn, stream_id, settings, items, text, response):
    if response.get("status") != "completed" or not response.get("id"):
        return
    delta, _ = _final(response)
    prefix = list(items)
    if text:
        prefix.append({"role": "assistant", "content": "".join(text)})
    for call in delta.get("tool_calls", ()):
        prefix.append({"type": "function_call", "call_id": call["id"], **call["function"]})
    state.update(
        connection=conn.id,
        stream=stream_id,
        previous=response["id"],
        settings=settings,
        length=len(prefix),
        digest=_digest(prefix),
    )


class ResponseSocket:
    def __init__(self, connect, max_tokens):
        self.connect = connect
        self.max_tokens = max_tokens
        self.lock = threading.Lock()
        self.current = None
        self.connections: WeakSet[_Connection] = WeakSet()
        self.handshake_failed_until = 0.0

    def close(self):
        with self.lock:
            active, self.current = list(self.connections), None
        for connection in active:
            connection.close()

    def _connection(self):
        if not self.current or self.current.ended or self.current.draining:
            # Peers can already be inside the transport, queued behind the first
            # handshake when the run's shared recovery gate observes an outage.
            if time.monotonic() < self.handshake_failed_until:
                raise HandshakeLost("OpenAI WebSocket 握手中断")
            try:
                self.current = _Connection(self.connect())
                self.connections.add(self.current)
            except (ImportError, AttributeError, TypeError) as exc:
                raise SocketUnavailable("WebSocket 客户端不可用") from exc
            except Exception as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                if code in (400, 404, 405, 426, 501):
                    raise SocketUnavailable("模型入口不支持 WebSocket") from None
                if code in (401, 403):
                    raise HandshakeDenied("OpenAI 未授权 WebSocket 请求") from None
                if code == 429:
                    error = ResponseThrottled("OpenAI WebSocket 握手限流（HTTP 429）")
                    error.not_submitted = True
                    raise error from None
                if isinstance(code, int) and 400 <= code < 500 and code != 408:
                    raise HandshakeDenied(f"OpenAI 拒绝 WebSocket 握手（HTTP {code}）") from None
                self.handshake_failed_until = time.monotonic() + 1
                raise HandshakeLost("OpenAI WebSocket 握手中断") from None
        return self.current

    def stream(self, model, messages, tools, cancel, timeout):
        request = response_request(model, messages, tools, output_options.get().limit(self.max_tokens))
        items = request.pop("input")
        settings = _digest(request)
        state = _lane.get()
        if state is None:
            state = {}
        yield from response_chunks(self._events(state, request, settings, items, cancel, timeout))

    def _events(self, state, request, settings, items, cancel, timeout):
        with self.lock:
            conn = self._connection()
            count = state.get("length", 0)
            continuation = (
                count
                and state["connection"] == conn.id
                and count < len(items)
                and settings == state["settings"]
                and _digest(items[:count]) == state["digest"]
            )
            stream_id = state["stream"] if continuation else uuid4().hex
            message = {"type": "response.create", "stream_id": stream_id, **request, "input": items}
            if continuation:
                message.update(previous_response_id=state["previous"], input=items[count:])
            state.clear()
            if cancel is not None and cancel.is_set():
                raise InterruptedError("cancelled")
            channel = conn.attach(stream_id)
            try:
                conn.ws.send(message)
            except Exception:
                conn.close()
                raise ResponseDisconnected("OpenAI WebSocket 发送中断") from None
        text = []
        retire = False
        started = False
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    # Pongs alone do not prove this connection can deliver a turn.
                    # Keep other in-flight turns, but route new attempts elsewhere.
                    retire = True
                    raise ResponseDisconnected("OpenAI WebSocket 响应超时")
                try:
                    event = channel.get(timeout=min(0.15, remaining))
                except queue.Empty:
                    continue
                if event is None:
                    raise ResponseDisconnected("OpenAI WebSocket 连接中断")
                kind = event.get("type")
                if kind in ("response.output_text.delta", "response.refusal.delta"):
                    text.append(event["delta"])
                elif kind == "response.completed":
                    _remember(state, conn, stream_id, settings, items, text, event["response"])
                elif kind in FAILURES:
                    code = failure_code(event)
                    ambiguous = event.get("_ambiguous")
                    usage = (event.get("response") or {}).get("usage") or event.get("usage")
                    if (code == "previous_response_not_found" and continuation
                            and not started and not ambiguous and not usage):
                        # The provider explicitly rejected the reference. Resend
                        # only this lane, using the local committed history.
                        conn.detach(stream_id)
                        yield from self._events(state, request, settings, items, cancel, timeout)
                        return
                    retire = code in RETRY_CONNECTION
                started = True
                if kind in FAILURES or kind in ("response.completed", "response.incomplete"):
                    event["incremental"] = bool(continuation)
                yield event
                deadline = time.monotonic() + timeout
        finally:
            conn.detach(stream_id, retire=retire)
