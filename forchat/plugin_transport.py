"""Typed factories at the two ends of the JSON plugin channel. No executable objects cross it."""

from __future__ import annotations

import subprocess
from threading import RLock
from uuid import uuid4

_SCOPED = ("agent_loop", "tool_pipeline")


class _RemoteInstance:
    """Each factory invocation owns a distinct opaque instance on the other side."""

    def __init__(self, channel):
        self._channel = channel
        self._id = uuid4().hex
        self._started = self._closed = False

    def _send(self, operation, data, **options):
        if self._closed:
            raise RuntimeError("服务实例已关闭")
        self._started = True
        return self._channel(operation, {**data, "session_id": self._id}, **options)

    def close(self):
        if not self._closed:
            self._closed = True
            if self._started:
                _result(self._channel("close", {"session_id": self._id}, timeout=3))


class RemoteModel(_RemoteInstance):
    def __init__(self, channel, config, metadata):
        super().__init__(channel)
        self._config = config
        self.name = metadata.get("id") or config["id"]
        self.default_model = next(iter(metadata["models"]), "")
        self._window = metadata.get("context_window")

    def context_window(self, model=""):
        return self._window

    def stream(self, model, messages, tools=None):
        return self.stream_with_cancel(model, messages, tools, None)

    def stream_with_cancel(self, model, messages, tools, cancel):
        request = {"model": model, "messages": messages, "tools": tools, "config": self._config}
        for packet in self._send("stream", request, cancel=cancel, timeout=300):
            if not isinstance(packet, dict):
                raise ValueError("模型插件须返回流式数据对象")
            yield packet


class RemoteTerminal(_RemoteInstance):
    def __init__(self, channel, options):
        super().__init__(channel)
        self._stopped = options.get("stopped")

    def execute(self, request):
        return _result(self._send("execute", request, cancel=self._stopped, timeout=request["timeout"]))


class RemoteScoped(_RemoteInstance):
    def __init__(self, channel, scope):
        super().__init__(channel)
        self.scope = scope

    def __call__(self, event):
        return self.invoke_with_cancel(event, None)

    def invoke_with_cancel(self, event, stopped):
        request = {"event": event}
        if not self._started:
            request["config"] = self.scope
        return _result(self._send("invoke", request, cancel=stopped))


def _result(packets):
    values = list(packets)
    if len(values) != 1:
        raise RuntimeError("插件调用缺少唯一回执")
    return values[0]


def remote_provider(service, channel, metadata):
    if service == "model":
        return lambda profile: RemoteModel(channel, profile, metadata)
    if service == "terminal":
        return lambda options: RemoteTerminal(channel, options)
    if service in _SCOPED:
        return lambda scope: RemoteScoped(channel, scope)
    return lambda request: _result(channel("call", request))


class _Slot:
    """No user factory or disposer runs under the connection-wide lock."""

    def __init__(self):
        self.lock = RLock()
        self.instance = None
        self.closed = False

    def acquire(self, factory, config):
        with self.lock:
            if self.closed:
                raise RuntimeError("服务实例已停止")
            if self.instance is None:
                self.instance = factory(config)
            return self.instance

    def close(self):
        with self.lock:
            self.closed = True
            instance, self.instance = self.instance, None
        if callable(dispose := getattr(instance, "close", None)):
            dispose()


class ServiceCalls:
    """Own instances for one connection. Aliases have independent state even with the same provider."""

    def __init__(self):
        self._instances = {}
        self._lock = RLock()
        self._closed = False

    def _get(self, key, factory, config):
        with self._lock:
            if self._closed:
                raise RuntimeError("插件已停止")
            if key not in self._instances:
                self._instances[key] = _Slot()
            slot = self._instances[key]
        return slot.acquire(factory, config)

    def execute(self, service, handler, method, request, cancel, *, scope=""):
        if service in ("model", "terminal", *_SCOPED):
            key = (scope, service, request["session_id"])
            if method == "close":
                with self._lock:
                    slot = self._instances.pop(key, None)
                if slot is not None:
                    slot.close()
                yield None
                return
        if service == "model":
            if method != "stream":
                raise ValueError("无效的模型操作")
            model, config = request["model"], request["config"]
            instance = self._get(key, handler, config)
            args = (model, request["messages"], request.get("tools"))
            stream = getattr(instance, "stream_with_cancel", None)
            yield from stream(*args, cancel.is_set) if callable(stream) else instance.stream(*args)
        elif service == "terminal":
            if method == "execute":

                def factory(config):
                    return _Terminal(handler, config)

                session = self._get(key, factory, {"session_id": request["session_id"]})
                yield session.execute(request, cancel)
            else:
                raise ValueError("无效的终端操作")
        elif service in _SCOPED:
            if method != "invoke":
                raise ValueError("无效的 Worker 服务操作")
            instance = self._get(key, handler, request.get("config"))
            invoke = getattr(instance, "invoke_with_cancel", None)
            yield invoke(request["event"], cancel.is_set) if callable(invoke) else instance(request["event"])
        elif method == "call":
            yield handler(request)
        else:
            raise ValueError("无效的服务操作")

    def close(self):
        with self._lock:
            self._closed = True
            instances, self._instances = self._instances, {}
        for slot in reversed(list(instances.values())):
            try:
                slot.close()
            except Exception:
                continue


class _Terminal:
    def __init__(self, factory, config):
        self._lock = RLock()
        self._cancel = None
        self._closed = False
        self.driver = factory({**config, "stopped": self.stopped})

    def stopped(self):
        return self._closed or (self._cancel is not None and self._cancel.is_set())

    def execute(self, request, cancel):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("上一条终端命令尚未停止")
        try:
            self._cancel = cancel
            if self.stopped():
                raise InterruptedError("终端已停止")
            result = self.driver.execute(request)
            if isinstance(result, subprocess.CompletedProcess):
                return {
                    "exit_code": result.returncode,
                    "stdout": result.stdout or "",
                    "stderr": result.stderr or "",
                    "cwd": str(getattr(self.driver, "cwd", None) or request["cwd"]),
                }
            return result
        finally:
            self._cancel = None
            self._lock.release()

    def close(self):
        self._closed = True
        self.driver.close()
