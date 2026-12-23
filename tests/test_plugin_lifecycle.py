"""Service graph, transactional plugin activation, cleanup and IPC failure handling."""
import json
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from _service_fixture import extensions, install

from forchat import registry
from forchat.plugin_inventory import plugin_inventory
from forchat.plugin_registry import PluginRegistry
from forchat.plugin_runtime import PluginRuntime
from forchat.provider_selection import model_binding
from forchat.services import ServiceUnavailable
from forchat.tool_bridge import build


def test_delayed_activation_stop_order_and_generation(tmp_path):
    events = []

    def source(ctx):
        ctx.provide("value", lambda data: data + 1)
        ctx.on_dispose(lambda: events.append("source"))

    def consumer(ctx):
        process = ctx.require("input")
        ctx.provide("output", lambda value: process(value) * 2)
        ctx.on_dispose(lambda: events.append(process(4)))

    with closing(PluginRuntime(tmp_path)) as runtime:
        assert runtime.mount("consumer", consumer, provides=["output"], requires={"input":"value:source"}) is None
        assert "consumer" in runtime.snapshot()["waiting"]
        runtime.mount("source", source, provides=["value"])
        first = runtime.services.resolve("output")
        assert first(3) == 8
        assert runtime.start_by_id("source") is runtime.hosts["source"]
        runtime.stop_plugin("source")
        assert events == [5, "source"]
        with pytest.raises(ServiceUnavailable):
            runtime.services.resolve("output")
        runtime.start_by_id("source")
        assert runtime.services.resolve("output")(1) == 4
        with pytest.raises(ServiceUnavailable):
            first(1)
        runtime.stop_plugin("consumer")
        runtime.restart_plugin("source")
        assert "consumer" not in runtime.hosts
    assert events == [5, "source", 5, "source", "source"]
    assert not runtime.services.catalog()
    runtime.close()
    assert not runtime.snapshot()["plugins"]
    runtime.ensure_started()
    assert runtime.services.resolve("model").provider == "deepseek"
    runtime.close()


def test_unmount_releases_registration_and_reinjects_a_new_generation(tmp_path):
    def consumer(ctx):
        ctx.provide("chain", ctx.require("value"))

    with closing(PluginRuntime(tmp_path)) as runtime:
        runtime.mount("up", lambda c: c.provide("value", lambda n:n+1), provides=["value"])
        runtime.mount("down", consumer, provides=["chain"], requires={"value":"value:up"})
        previous = runtime.services.resolve("chain")
        assert previous(3) == 4
        assert runtime.unmount("up") and not runtime.unmount("up")
        assert "up" not in runtime.snapshot()["plugins"]
        assert "down" in runtime.snapshot()["waiting"]
        runtime.mount("up", lambda c: c.provide("value", lambda n:n+2), provides=["value"], version="2")
        assert runtime.services.resolve("chain")(3) == 5
        with pytest.raises(ServiceUnavailable):
            previous(3)
        runtime.stop_plugin("up")
        assert not runtime.errors


def test_activation_rollback_disposal_and_invalid_registration(tmp_path):
    events = []

    def register(ctx):
        ctx.provide("tags", str)
        ctx.tool("hello")(lambda: "hello")
        ctx.on_dispose(lambda: events.append("dispose"))
        return lambda: events.append("returned")

    def start(ctx):
        events.append("start")
        raise RuntimeError("cannot start")

    with closing(PluginRuntime(tmp_path)) as host:
        with pytest.raises(RuntimeError, match="cannot start"):
            host.mount("broken", register, provides=["tags"], start=start, stop=lambda c: events.append("stop"))
        assert events == ["start","stop","returned","dispose"]
        assert not host.services.catalog("tags") and "broken.hello" not in registry.REGISTRY
        with pytest.raises(ValueError, match="不匹配"):
            host.mount("mismatch", register, provides=["missing"])
        with pytest.raises(ValueError, match="重复注册"):
            host.mount("twice", lambda ctx: (ctx.provide("n", str),ctx.provide("n", int)), provides=["n"])
        with pytest.raises(ValueError, match="未注入"):
            host.mount("spy", lambda ctx: ctx.require("model"))
        with pytest.raises(ValueError, match="重复"):
            host.mount("deepseek", register)
        assert host.services.resolve("model").provider == "deepseek"
        assert set(host.errors) == {"broken","mismatch","twice","spy"}


def test_cycles_missing_and_ambiguous_providers_never_execute_entries(tmp_path):
    with closing(PluginRuntime(tmp_path)) as host:
        for name, other in (("a","b"), ("b","a"), ("loop","loop"), ("unmet","absent")):
            host.mount(name, lambda ctx: pytest.fail("not ready"), provides=[name],
                       requires={"upstream":f"{other}:{other}"})
        waiting = host.snapshot()["waiting"]
        assert all("循环依赖" in waiting[name] for name in ("a","b","loop"))
        assert "absent" in waiting["unmet"]
        for name in ("one", "two"):
            host.mount(name, lambda ctx: ctx.provide("duplicate", int), provides=["duplicate"])
        with pytest.raises(ServiceUnavailable, match="多个"):
            host.services.resolve("duplicate")
        assert host.services.resolve("duplicate", "two")("3") == 3


def test_process_and_trusted_plugins_share_registration_contract(tmp_path):
    folder = extensions(tmp_path, runtime="inprocess")
    with closing(PluginRuntime(tmp_path)) as denied:
        denied.ensure_started()
        assert "explicit" in str(denied.errors) or "显式信任" in str(denied.errors)
    with closing(PluginRuntime(tmp_path, trusted={"shared","example"})) as host:
        host.ensure_started()
        assert registry.execute("example.check","{}") == "label-tool"
        assert len(list(model_binding(provider_id="example", directory=host.services).stream("tiny", []))) == 2
        stored_tool = build()["example.check"][1]
        host.restart_plugin("example")
        assert "已停用" in stored_tool("{}")
        assert registry.execute("example.check","{}") == "label-tool"
        assert host.services.resolve("compression","example")({"mode":"auto","messages":[]})["summary"] == "short-auto"
    assert (folder / "events").read_text("utf8").splitlines()[-2:] == ["stop","label-disposed"]
    assert "example.check" not in registry.REGISTRY


def test_process_plugin_crash_rolls_back_transitive_dependencies(tmp_path):
    folder = install(tmp_path, "origin", """
        import os
        def register(ctx):
            @ctx.provide("sample")
            def crash(request):
                os._exit(17)
    """, ["sample"])
    install(tmp_path, "consumer", """
        def register(ctx):
            ctx.require("source")
            ctx.provide("summary", str)
            ctx.tool("run")(lambda: "ok")
    """, ["summary"], requires={"source":"sample:origin"})
    with closing(PluginRuntime(folder.parent)) as host:
        host.ensure_started()
        assert not host.errors
        assert "consumer.run" in registry.REGISTRY
        with pytest.raises(RuntimeError):
            host.services.resolve("sample")({})
        deadline = time.monotonic()+5
        while "origin" not in host.snapshot()["errors"]:
            assert time.monotonic()<deadline
            time.sleep(.03)
        assert "consumer.run" not in registry.REGISTRY
        assert "consumer" in host.snapshot()["waiting"]
        assert not host.services.catalog("summary")
        host.restart_plugin("origin")
        assert registry.execute("consumer.run", "{}") == "ok"


def test_grants_survive_restart_and_failed_process_never_publishes(tmp_path):
    folder = install(tmp_path, "granted", """
        def register(ctx):
            ctx.provide("demo", str)
    """, ["demo"], permissions=["network"])
    with closing(PluginRuntime(tmp_path)) as host:
        host.ensure_started()
        assert "granted" in host.errors
        host.grant_plugin("granted", {"network"})
        assert host.restart_plugin("granted").grants >= {"network"}
        previous = host.services.resolve("demo")
        (folder / "plugin.py").write_text("def register(ctx):\n    raise ValueError('bad entry')\n",encoding="utf8")
        with pytest.raises(RuntimeError):
            host.restart_plugin("granted")
        assert not host.services.catalog("demo")
        with pytest.raises(ServiceUnavailable):
            previous("old")
        host.revoke_plugin("granted", {"network"})
        with pytest.raises(PermissionError):
            host.start_by_id("granted")


def test_registry_and_runtime_use_one_install_location(tmp_path,monkeypatch):
    monkeypatch.delenv("FORCHAT_PLUGINS", raising=False)
    monkeypatch.setenv("FORCHAT_DATA_DIR",str(tmp_path/"userdata"))
    source = install(tmp_path/"incoming","my-formatter","""
        def register(ctx):
            ctx.provide("formatting", str)
    """, ["formatting"])
    catalog = PluginRegistry()
    catalog.install(source)
    assert (tmp_path/"userdata/plugins/my-formatter/plugin.json").exists()
    assert catalog.get("browser")
    empty = SimpleNamespace(plugin=lambda name: {})
    with closing(PluginRuntime()) as host:
        inventory = plugin_inventory(catalog, empty, host.snapshot())
        assert not host.services.catalog("formatting")
        first = next(row for row in inventory if row["id"] == source.name)
        assert first["lifecycle"]["status"] == "stopped"
        assert "entry" not in first["manifest"]
        host.ensure_started()
        assert host.services.resolve("formatting")(8) == "8"
        host.stop_plugin(source.name)
        assert not host.services.catalog("formatting")


@pytest.mark.parametrize("patch", [
    {"provides":["terminal"], "permissions":[]}, {"provides":["model","model"]},
    {"requires":{"x":"foo::bar"}}, {"entry":"../outside.py"}, {"id":"../escaped"},
    {"id":13}, {"permissions":[{}]}, {"version":[]},
])
def test_invalid_manifests_do_not_run(tmp_path, patch):
    folder = install(tmp_path,"bad","raise AssertionError()")
    manifest = json.loads((folder/"plugin.json").read_bytes())
    with pytest.raises(ValueError):
        PluginRegistry.validate({**manifest,**patch})

def test_process_injection_of_typed_services_and_default_compression(tmp_path):
    extensions(tmp_path)
    install(tmp_path, "consumer", """
        def register(ctx):
            model = ctx.require("predict")({})
            terminal = ctx.require("shell")({})
            ctx.on_dispose(terminal.close)
            ctx.on_dispose(model.close)
            compact = ctx.require("brief")

            @ctx.provide("exercise")
            def exercise(request):
                packets = list(model.stream("tiny", []))
                result = terminal.execute({"command":"echo nested", "cwd":request, "defaults":{}, "timeout":15})
                summary = compact({"mode":"manual","summary":"ok"})
                return [packets[-1]["choices"][0]["delta"]["content"], result["stdout"], summary]
    """, ["exercise"], requires={"predict":"model:example","shell":"terminal:example","brief":"compression"})
    with closing(PluginRuntime(tmp_path,trusted={"consumer"})) as runtime:
        runtime.ensure_started()
        assert not runtime.errors
        run = runtime.services.resolve("exercise")
        assert run(str(tmp_path)) == [" · tiny","extension-result 1 echo nested",{"summary":"ok"}]
        runtime.stop_plugin("standard")
        assert "consumer" in runtime.snapshot()["waiting"]
        assert "example" in runtime.hosts
        runtime.start_by_id("standard")
        assert runtime.services.resolve("exercise")(str(tmp_path))[1] == "extension-result 1 echo nested"


def test_unqualified_dependency_is_not_bound_by_directory_order(tmp_path):
    code = "def register(ctx): ctx.provide('text', str)"
    install(tmp_path, "alpha", code, ["text"])
    install(tmp_path, "beta", "def register(ctx): ctx.require('do')", requires={"do":"text"})
    install(tmp_path, "gamma", code, ["text"])
    with closing(PluginRuntime(tmp_path)) as runtime:
        runtime.ensure_started()
        assert "多个" in runtime.snapshot()["waiting"]["beta"]
        assert "beta" not in runtime.hosts
