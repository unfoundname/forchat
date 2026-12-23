"""Offline extension module, installed only in a test's private plugin directory."""
import json
from textwrap import dedent

EXTENSION = r'''
import json
import os
import time
from pathlib import Path

from forchat.providers import tool_chunks


def mark(file, text):
    with Path(__file__).with_name(file).open("a", encoding="utf-8") as out:
        out.write(text + "\n")


class Model:
    def __init__(self, profile):
        assert "api_key" not in profile
        assert not os.environ.get("DEEPSEEK_API_KEY")
        self.name = profile["id"]
        self.count = 0

    def stream_with_cancel(self, model, messages, tools, stopped):
        if model == "slow":
            mark("events", "slow")
            while not stopped():
                time.sleep(.01)
            mark("events", "cancelled")
            return
        yield from self.stream(model, messages, tools)

    def stream(self, model, messages, tools=None):
        self.count += 1
        mark("events", model)
        if model == "tiny" and tools:
            call = ("report", {"verdict":"PASS","summary":"插件回复 · " + model + " · " + str(self.count)})
            yield from tool_chunks([call])
            return
        if model == "tiny":
            yield {"choices":[{"delta":{"content":"插件回复"}}]}
            yield {"choices":[{"delta":{"content":" · " + model},"finish_reason":"stop"}]}
            return
        names = [t["function"]["name"] for t in tools]
        assert "bash" in names and "compress" in names and "report" in names
        text = json.dumps(messages, ensure_ascii=False)
        if "short-" in text:
            call = ("report", {"verdict":"PASS","summary":"received " + model})
        elif "extension-result" in text:
            call = ("compress", {"ranges":[{"start":1,"end":1,"summary":"ok"}]})
        else:
            call = ("bash", {"command":"Write-Output test"})
        yield from tool_chunks([call])


class Terminal:
    def __init__(self, config):
        self.commands = []
        self.id = config["session_id"]
        self.stopped = config["stopped"]

    def execute(self, request):
        assert request["session_id"] == self.id
        self.commands.append(request["command"])
        mark("events", "terminal-" + str(len(self.commands)))
        return {"exit_code":0, "stdout":"extension-result " + str(len(self.commands)) + " " + str(request["command"]),
                "cwd":request["cwd"]}

    def close(self):
        mark("events", "terminal-closed")


def register(ctx):
    fact = ctx.require("prefix")
    ctx.provide("model", Model, models=["tiny","code","slow"], label=fact({"name":"模型"}))
    ctx.provide("terminal", Terminal, label="示例终端")

    @ctx.provide("compression", label="示例摘要")
    def compress(request):
        mark("events", request["mode"])
        assert all("reasoning_content" not in message for message in request["messages"])
        return {"summary":"short-" + request["mode"]}

    @ctx.tool("check")
    def check():
        return fact({"name":"tool"})

    @ctx.on_dispose
    def released():
        mark("events", fact({"name":"disposed"}))


def start(ctx):
    mark("events", "start")


def stop(ctx):
    mark("events", "stop")
'''


def install(root, name, code, provides=(), **options):
    plugin = root / name
    plugin.mkdir(parents=True, exist_ok=True)
    manifest = {
        "id":name, "name":name, "runtime":"process", "api_version":"2", "manifest_version":"2",
        "entry":"plugin.py", "version":"1.0", "permissions":["process"], "provides":list(provides),
        "capabilities":["provider","tools"], **options,
    }
    (plugin / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (plugin / "plugin.py").write_text(dedent(code), encoding="utf-8")
    return plugin


def extensions(root, **options):
    install(root, "shared", """
        def register(ctx):
            ctx.provide("labels", lambda data: "label-" + data["name"])
    """, ["labels"], **options)
    return install(root, "example", EXTENSION, ["model", "terminal", "compression"],
                   requires={"prefix":"labels:shared"}, **options)


def settings():
    return {"service_providers":{"terminal":"example","compression":"example"},
            "worker_models":{"default":"example:tiny","allowed":["example:tiny","example:code"],
                             "templates":{"dispatch":{"author":"example:code"}}},
            "chat_default":{"provider_id":"example","model":"tiny"}}
