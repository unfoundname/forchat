"""Process plugin endpoint. Stdout belongs to the protocol, plugin prints go to stderr."""
from __future__ import annotations

import json
import os
import runpy
import sys
from functools import partial
from pathlib import Path

from .plugin_registry import PluginRegistry
from .plugin_rpc import Channel
from .plugin_runtime_sdk import PluginContext, activate
from .plugin_transport import ServiceCalls, remote_provider
from .tool_output import ToolOutput, as_output


class Child:
    def __init__(self, directory, manifest, reader, writer):
        self.directory = directory
        self.manifest = manifest
        self.channel = Channel(reader, writer, self.handle)
        self.ctx = None
        self.services = ServiceCalls()

    def dependency(self, alias, action, request, **options):
        return self.channel.stream("dependency", {"alias": alias, "action": action, "request": request}, **options)

    def start(self, data):
        if self.ctx is not None or data["manifest"] != self.manifest:
            raise ValueError("插件清单已变化，请重新加载")
        entry = self.directory / self.manifest["entry"]
        if entry.resolve() != entry or not entry.is_file():
            raise ValueError("无效的插件入口")
        module = runpy.run_path(str(entry), run_name="__forchat_plugin__")
        register = module.get("register")
        if not callable(register):
            raise ValueError("plugin entry must define register(ctx)")
        deps = {alias: remote_provider(record["service"], partial(self.dependency, alias), record)
                for alias, record in data["dependencies"].items()}
        ctx = PluginContext(self.manifest["id"], deps, emit=self.channel.send)
        self.ctx = activate(ctx, self.manifest, register, module.get("start"), module.get("stop"))
        return {
            "tools": [{key: item[key] for key in ("name", "description", "parameters", "parallel_safe")}
                      for item in ctx.tools.values()],
            "services": {kind: meta for kind, (_, meta) in ctx.providers.items()},
        }

    def handle(self, frame, cancel):
        method, data = frame.get("method"), frame["data"]
        if method == "activate":
            yield self.start(data)
        elif method == "shutdown":
            self.close()
            yield True
        elif self.ctx is None:
            raise RuntimeError("插件尚未启动")
        elif method == "tool":
            tool = self.ctx.tools[data["name"]]
            result = as_output(tool["handler"](**data["arguments"]))
            yield {"content":str(result),"value":result.value} if isinstance(result, ToolOutput) else result
        elif method == "service":
            kind = data["service"]
            handler = self.ctx.providers[kind][0]
            yield from self.services.execute(kind, handler, data["action"], data["request"], cancel)
        else:
            raise ValueError("未知的插件操作")

    def close(self):
        self.services.close()
        if self.ctx is not None:
            self.ctx.close()


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    plugin_dir = Path(sys.argv[1]).resolve()
    proto = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr
    manifest = PluginRegistry.validate(json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8")))
    if manifest.get("manifest_version") != "2" or manifest.get("runtime") != "process":
        return 3
    sys.path.insert(0, str(plugin_dir))
    app = Child(plugin_dir, manifest, sys.stdin, proto)
    try:
        app.channel.read()
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
