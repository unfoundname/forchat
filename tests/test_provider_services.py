"""Exercise named services through their consumers, including the actual Worker loop."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from types import SimpleNamespace

import pytest
from _service_fixture import extensions, settings

from forchat import registry
from forchat.chat_providers import resolve_chat_turn
from forchat.isolation import LocalDevelopment, isolation_scope, workspace_scope
from forchat.plugin_runtime import PluginRuntime
from forchat.powershell_session import worker_shell_scope
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.project_console import ProjectConsole
from forchat.provider_selection import model_binding
from forchat.services import ServiceUnavailable
from forchat.settings_store import SettingsStore
from forchat.tool_bridge import build
from forchat.tools.run_command import run_command
from forchat.worker_models import project_provider


def wait_for(condition, timeout=6):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(.02)


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    folder = extensions(tmp_path / "plugins")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "host-only-test-value")
    with closing(PluginRuntime(folder.parent)) as host:
        host.ensure_started()
        assert not host.errors, host.snapshot()
        store = SettingsStore(tmp_path / "profile.json", services=host.services)
        public = store.save(settings())
        assert "host-only-test-value" not in json.dumps(public)
        yield host, folder, store


@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_registered_services_in_a_worker(tmp_path, monkeypatch, bundle, mode):
    host, folder, store = bundle
    monkeypatch.setenv("FORCHAT_CONTEXT_MESSAGES", "3" if mode == "auto" else "100")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name":"dispatch", "entry":"author", "version":1,
        "limits":{"shared_workspace":True,"max_wall_seconds":25},
        "workers":{"author":{"role":"Use the terminal.", "tools":["bash", "report"],
                            "explicit_tools":True, "max_rounds":5}},
    }, tmp_path, known_tools=set(tools))
    routes = store.run_models(workflow)
    selected = routes.select("author")
    assert selected.model == "code" and selected.provider_id == "example"
    worker_services = store.providers()
    assert store.providers(worker_services.snapshot()).terminal is worker_services.terminal
    rt = Runtime(workflow, selected.provider, tmp_path / "run", model=selected.model,
                 external_tools=tools, workspace=RunWorkspace.at(tmp_path / "project"),
                 isolation=LocalDevelopment(), providers=worker_services)
    rt.worker_models = routes
    try:
        worker = rt.start("Exercise the plugin for this test")
    finally:
        rt.log.close()
    assert worker.report and worker.report.verdict == "PASS", (worker.status, worker.report, rt.dir)
    assert worker.report.summary == "received code"
    event, = rt.log.query(type="context_compacted")
    assert event["compression_provider"] == "example" and event["tool_pairs"] == 1
    original = json.loads((rt.dir / event["archive"]).read_bytes())["messages"]
    assert original[0]["tool_calls"][0]["function"]["name"] == "bash"
    assert original[1]["tool_call_id"] == original[0]["tool_calls"][0]["id"]
    assert "extension-result 1" in original[1]["content"]
    events = (folder / "events").read_text("utf-8").splitlines()
    assert mode in events and events.count("terminal-closed") == 1


def test_concurrent_cancel_is_per_request_and_stop_invalidates_bindings(bundle, tmp_path):
    runtime, folder, store = bundle
    profile, client = resolve_chat_turn(store.data, None, store.services)
    assert profile == "tiny"
    other, model = project_provider(SimpleNamespace(settings_store=store))
    assert model == profile
    routes = store.providers()
    cancelled = Event()
    stream = client.transport("slow")
    def log():
        return (folder / "events").read_text("utf8").splitlines()

    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(list, stream([], [], cancelled))
        try:
            wait_for(lambda: "slow" in log())
            assert len(list(other.stream(model, []))) == 2
        finally:
            cancelled.set()
        with pytest.raises(InterruptedError):
            pending.result(timeout=4)
        wait_for(lambda: "cancelled" in log())
    assert len(list(client.stream(profile, []))) == 2
    assert registry.execute("example.check", "{}") == "label-tool"
    with workspace_scope(tmp_path), isolation_scope(LocalDevelopment()), worker_shell_scope(provider=routes.terminal):
        assert "extension-result 1" in run_command("Write-Output one")
        assert "extension-result 2" in run_command(["node", "--version"])
        runtime.stop_plugin("shared")
        assert "已停用" in run_command("Write-Output after")
    assert log()[-3:] == ["terminal-closed", "stop", "label-disposed"]
    assert runtime.snapshot()["plugins"]["example"]["status"] == "waiting"
    assert "example.check" not in registry.REGISTRY
    runtime.start_by_id("shared")
    assert registry.execute("example.check", "{}") == "label-tool"
    with pytest.raises(ServiceUnavailable):
        list(client.stream(model, []))
    with pytest.raises(ServiceUnavailable):
        routes.compression({"mode":"auto"})
    assert store.providers().compression({"mode":"auto","messages":[]}) == {"summary":"short-auto"}


def test_new_terminal_sees_updated_settings_existing_terminal_keeps_its_binding(bundle, tmp_path):
    runtime, folder, store = bundle
    before = store.providers()
    changed = Event()
    monitor = SimpleNamespace(wake=changed.set)
    with closing(ProjectConsole(tmp_path, "demo", monitor, terminal_provider=store.terminal)) as console:
        tab, = console.channels.values()
        assert "示例终端" in tab.name
        store.save({"service_providers":{"terminal":runtime.services.default_id("terminal")}})
        console.perform({"action":"new"})
        assert changed.is_set()
        assert list(console.channels.values())[-1].shell.provider is not before.terminal
        for index in (1, 2):
            console.perform({"action":"run","id":tab.id,"command":"echo hi"})
            wait_for(lambda: tab.state != "running")
            assert tab.state == "done" and tab.code == 0
            assert any(f"extension-result {index}" in line["text"] for line in tab.lines)
    assert "terminal-closed" in (folder / "events").read_text("utf8")
    with pytest.raises(ServiceUnavailable):
        store.providers(before.snapshot())


def test_model_and_service_snapshots_reject_replaced_plugin_even_at_same_version(bundle):
    runtime, folder, store = bundle
    wf = SimpleNamespace(name="dispatch")
    models = store.run_models(wf).snapshot()
    snapshot = store.providers().snapshot()
    assert store.run_models(wf, snapshot=models).snapshot() == models
    assert "host-only-test-value" not in json.dumps([models, snapshot])
    entry = folder / "plugin.py"
    entry.write_text(entry.read_text("utf8") + "\n# different code", encoding="utf8")
    runtime.restart_plugin("example")
    with pytest.raises(ValueError):
        store.run_models(wf, snapshot=models)
    with pytest.raises(ServiceUnavailable):
        store.providers(snapshot)
    runtime.stop_plugin("example")
    assert store.public()["service_providers"]["terminal"] == "example"
    with pytest.raises(ServiceUnavailable):
        store.terminal()
    with pytest.raises(ServiceUnavailable):
        store.run_models(wf)


def test_typed_plugin_settings_are_transactional(tmp_path):
    with closing(PluginRuntime(tmp_path)) as runtime:
        store = SettingsStore(tmp_path / "profile", services=runtime.services)
        first = store.public()
        assert "deepseek" in [m["id"] for m in first["chat_providers"]]
        plugin = extensions(tmp_path)
        runtime.ensure_started()
        after = store.save({"service_providers":{"compression":"example"}})
        assert after["service_providers"]["compression"] == plugin.name
        assert "worker_models" not in store.data
        saved = store.path.read_bytes()
        for patch in [{"service_providers":{"terminal":"unknown"}},
                      {"model_revision":first["model_revision"], "service_providers":{"compression":"standard"}},
                      {"service_providers":{"other":"example"}},
                      {"chat_provider":{"id":"example","api_key":"wrong"}}]:
            with pytest.raises(ValueError):
                store.save(patch)
            assert store.path.read_bytes() == saved
        runtime.stop_plugin("deepseek")
        assert store.public()["worker_models"]["default"].startswith("deepseek:")
        with pytest.raises(ServiceUnavailable):
            model_binding(directory=runtime.services)


def test_dormant_chat_plugin_does_not_block_editing_another_endpoint(bundle):
    host, _, store = bundle
    store.save({"worker_models":{"default":"deepseek:deepseek-flash","allowed":["deepseek:deepseek-flash"],
                                 "templates":{}}})
    host.stop_plugin("example")
    updated = store.save({"chat_provider":{"id":"openai","models":["custom"]}})
    assert updated["chat_default"] == {"provider_id":"example","model":"tiny"}
    with pytest.raises(ServiceUnavailable):
        resolve_chat_turn(store.data, None, store.services)

def test_failed_compression_does_not_replace_original_messages(tmp_path):
    from forchat.primitives.runtime_compact import CompactMixin

    seen=[]
    events=[]
    def register(ctx):
        @ctx.provide("compression")
        def broken(payload):
            seen.append(json.dumps(payload))
            payload["messages"].clear()
            return {"summary":None}

    with closing(PluginRuntime(tmp_path)) as runtime:
        runtime.mount("bad",register,provides=["compression"])
        provider = runtime.services.resolve("compression","bad")
        log = SimpleNamespace(append=lambda event, **fields:events.append((event,fields)))
        worker = SimpleNamespace(id="w",task="x",delivery=1,last_instruction="x")
        host = SimpleNamespace(log=log,providers=SimpleNamespace(compression=provider))
        raw=[{"role":"assistant","content":[{"type":"image_url","image_url":{"url":"hidden-pixels"}}],
              "reasoning_content":"internal"}]
        with pytest.raises(ValueError,match="保留原文"):
            CompactMixin._compression_decision(host,worker,raw,manual="ok")
        assert CompactMixin._compression_decision(host,worker,raw) == ("digest","")
        assert len(raw)==1 and raw[0]["reasoning_content"]=="internal"
        assert not any(s in str(seen) for s in ("hidden-pixels","internal"))
        assert [name for name,_ in events] == ["compact_provider_failed"]*2
