"""One plugin generation. Both transports construct and seal a PluginContext."""
from __future__ import annotations

import os
import runpy
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import suppress
from functools import partial
from pathlib import Path

from . import registry
from .env_scrub import clean_environ
from .exec import kill_tree, release, spawn
from .plugin_rpc import Channel
from .plugin_runtime_sdk import PluginContext, activate
from .plugin_transport import ServiceCalls, remote_provider

ENFORCED_PERMISSIONS = {"process", "network", "filesystem"}


class PluginHost:
    def __init__(self, folder, manifest, grants, *, hooks=None, defaults=()):
        self.plugin_dir = folder
        self.manifest = manifest
        self.plugin_id = manifest["id"]
        self.grants = set(grants)
        self.hooks = hooks
        self.defaults = tuple(defaults)
        self.started_at = None
        self.process: subprocess.Popen | None = None
        self.channel: Channel | None = None
        self.ctx: PluginContext | None = None
        self.dependencies = {}
        self.registrations = {}
        self.events: deque[dict] = deque(maxlen=32)
        self._calls = ServiceCalls()
        self._stderr: deque[str] = deque(maxlen=3)
        self._guard = threading.RLock()
        self.sandbox = False

    @property
    def tools(self):
        return self.ctx.tools if self.ctx else {}

    def status(self):
        if self.started_at is None:
            return "stopped"
        if self.channel and (self.channel.closed.is_set() or self.process is None or self.process.poll() is not None):
            return "exited"
        return "running"

    def start(self, dependencies, on_exit):
        self.dependencies = dependencies
        context = PluginContext(self.plugin_id, dependencies, emit=self.events.append)
        if self.manifest["runtime"] == "process":
            self._spawn(on_exit)
            try:
                self.ctx = activate(context, self.manifest, self._connect)
            except BaseException:
                self.stop()
                raise
        else:
            hooks = self.hooks
            if hooks is None:
                path = self.plugin_dir / self.manifest["entry"]
                if path.resolve() != path or not path.is_file():
                    raise ValueError("无效的插件入口")
                hooks = runpy.run_path(str(path), run_name="__forchat_plugin__")
            self.ctx = activate(context, self.manifest, hooks["register"], hooks.get("start"), hooks.get("stop"))
        self.started_at = time.time()

    def _spawn(self, on_exit):
        root = Path(__file__).resolve().parent.parent
        command = ([sys.executable, "--plugin-child"] if getattr(sys, "frozen", False)
                   else [sys.executable, "-P", "-m", "forchat.plugin_child"])
        self.sandbox = os.environ.get("FORCHAT_PLUGIN_SANDBOX") == "1"
        env = clean_environ({
            "PYTHONPATH": str(root), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
            "FORCHAT_SANDBOX": "appcontainer", "FORCHAT_SANDBOX_MODE": "workspace-write",
            "FORCHAT_SANDBOX_WORKSPACE": str(self.plugin_dir),
            "FORCHAT_SANDBOX_READ_ROOTS": str(root / "forchat"),
            "FORCHAT_SANDBOX_NETWORK": "allow" if "network" in self.manifest.get("permissions", []) else "deny",
        })
        child = self.process = spawn([*command, str(self.plugin_dir)], cwd=self.plugin_dir, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     sandbox=self.sandbox)

        def exited():
            if self.channel is channel and self.started_at is not None:
                on_exit(self, channel)

        def stderr():
            if child.stderr is None:
                return
            try:
                for line in child.stderr:
                    self._stderr.append(line[:300].strip())
            except (OSError, ValueError):
                pass

        channel = self.channel = Channel(child.stdout, child.stdin, self._dependency, on_exit=exited,
                                         on_event=self.events.append)
        threading.Thread(target=channel.read, name="plugin-reader", daemon=True).start()
        threading.Thread(target=stderr, name="plugin-stderr", daemon=True).start()

    def _dependency(self, packet, cancel):
        if packet.get("method") != "dependency":
            raise PermissionError("插件只能调用清单声明的依赖")
        data = packet["data"]
        ref = self.dependencies[data["alias"]]
        ref.check()
        request = data["request"]
        if ref.service == "model" and data["action"] == "stream":
            if ref.metadata.get("configurable"):
                profile = request["config"]
                if not isinstance(profile.get("api_key"), str) or not profile["api_key"].strip():
                    raise PermissionError("调用端点适配器的插件必须提供自己的凭据")
                request["config"] = {"api_key":profile["api_key"], "protocol":ref.provider,
                                     "base_url":profile.get("base_url")}
            else:
                request["config"] = {"id":ref.provider, "models":ref.metadata["models"]}
        yield from self._calls.execute(ref.service, ref, data["action"], request, cancel, scope=data["alias"])

    def _connect(self, ctx):
        channel = self.channel
        if channel is None:
            raise RuntimeError("插件服务连接已关闭")
        info = {alias: dict(ref.public(), service=ref.service) for alias, ref in self.dependencies.items()}
        try:
            ready = channel.request("activate", {"manifest": self.manifest, "dependencies": info}, 60)
        except RuntimeError as exc:
            raise RuntimeError(f"{self.plugin_id} 启动失败：{exc} {' '.join(self._stderr)}"[:480]) from exc
        for item in ready["tools"]:
            name = item["name"]
            ctx.tool(name, description=item["description"], parameters=item["parameters"],
                     parallel_safe=item["parallel_safe"])(
                self._tool_callback(channel, name))
        for service, metadata in ready["services"].items():
            def request(action, payload, *, _service=service, **options):
                return channel.stream("service", {"service": _service, "action": action, "request": payload}, **options)
            ctx.provide(service, remote_provider(service, request, metadata), **metadata)

    @staticmethod
    def _tool_callback(channel, name):
        def execute(**args):
            from .tool_output import ToolOutput

            result = channel.request("tool", {"name": name, "arguments": args})
            return ToolOutput(**result) if isinstance(result, dict) else result
        return execute

    def command(self, name, raw):
        context = self.ctx
        if context is None or self.status() != "running":
            return "错误：插件已停用"
        return registry.execute_tool(registry.Tool(name, "", {}, func=context.tools[name]["handler"]), raw)

    def register_tools(self):
        for name, spec in self.tools.items():
            full = f"{self.plugin_id}.{name}"
            if full in registry.REGISTRY:
                raise ValueError(f"工具已存在：{full}")
            registry.register_external(full, spec["description"], spec["parameters"], partial(self.command, name),
                                       parallel_safe=spec["parallel_safe"])
            self.registrations[full] = registry.REGISTRY[full]

    def stop(self, timeout=2.0):
        with self._guard:
            self.started_at = None
            for name, tool in self.registrations.items():
                if registry.REGISTRY.get(name) is tool:
                    registry.unregister(name)
            self.registrations.clear()
            context, self.ctx = self.ctx, None
            channel, self.channel = self.channel, None
            child, self.process = self.process, None
            try:
                if context:
                    context.close()
                if channel and not channel.closed.is_set():
                    with suppress(OSError, RuntimeError):
                        channel.request("shutdown", {}, timeout)
            finally:
                self._calls.close()
                if channel:
                    channel.close()
                if child:
                    if child.stdin:
                        with suppress(OSError, ValueError):
                            child.stdin.close()
                    if child.poll() is None and context is not None:
                        with suppress(OSError, subprocess.TimeoutExpired):
                            child.wait(timeout=min(.5, timeout))
                    if child.poll() is None:
                        with suppress(OSError):
                            kill_tree(child)
                    with suppress(OSError, subprocess.TimeoutExpired):
                        child.wait(timeout=timeout)
                    release(child)
                    for stream in (child.stdin, child.stdout, child.stderr):
                        if stream:
                            with suppress(OSError, ValueError):
                                stream.close()
                self.dependencies = {}
