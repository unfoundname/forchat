"""Worker-level services must be observable through the ordinary Runtime and plugin APIs."""

from contextlib import closing

from forchat.plugin_runtime import PluginRuntime
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider
from forchat.settings_store import SettingsStore
from forchat.tool_bridge import build


def workflow(path, tools, *, options=None):
    return WorkflowDef.from_dict(
        {
            "name": "dual",
            "entry": "author",
            "version": 1,
            "limits": {"shared_workspace": True, "max_wall_seconds": 30},
            "workers": {
                "author": {
                    "role": "Deliver the result.",
                    "tools": ["read", "report"],
                    "explicit_tools": True,
                    "max_rounds": 8,
                    **(options or {}),
                }
            },
        },
        path,
        known_tools=set(tools),
    )


def selection(**overrides):
    return {"worker_services": {"templates": {"dual": {"author": overrides}}}}


def test_plugin_can_drive_a_worker_without_a_model_and_releases_its_instance(tmp_path):
    closed = []

    class Reader:
        def __init__(self, scope):
            self.scope = scope

        def __call__(self, event):
            if event["kind"] == "start":
                return {"op": "tool", "name": "read", "arguments": {"path": "fact.txt"}}
            return {
                "op": "tool",
                "name": "report",
                "arguments": {"verdict": "PASS", "summary": event["results"][0]["content"]},
            }

        def close(self):
            closed.append(self.scope["worker_id"])

    with closing(PluginRuntime(tmp_path)) as host:
        host.mount("reader", lambda ctx: ctx.provide("agent_loop", Reader), provides=["agent_loop"])
        tools = build()
        store = SettingsStore(tmp_path / "settings.json", services=host.services)
        public = store.save(selection(agent_loop="reader"))
        assert {"reader", "react"} <= {item["id"] for item in public["service_options"]["agent_loop"]}
        space = RunWorkspace.at(tmp_path / "project")
        (space.root / "fact.txt").write_text("independent signal", encoding="utf8")
        rt = Runtime(
            workflow(tmp_path, tools),
            FakeProvider([]),
            tmp_path / "run",
            workspace=space,
            providers=store.providers(),
            external_tools=tools,
        )
        try:
            worker = rt.start("Read fact.txt")
        finally:
            rt.log.close()
        assert worker.status == "done" and "independent signal" in worker.report.summary
        assert closed == [worker.id]
        assert not rt.log.query(type="round_start")
        assert [e["tool"] for e in rt.log.query(type="tool_call")] == ["read", "report"]


def test_process_controller_can_choose_between_model_and_tools(tmp_path):
    from _service_fixture import install

    from forchat.providers import tool_chunks

    install(
        tmp_path,
        "review",
        """
        class Review:
            def __init__(self, scope):
                self.worker = scope["worker_id"]

            def __call__(self, event):
                if event["kind"] == "start":
                    return {"op":"model"}
                if event["kind"] == "proposal":
                    return {"op":"execute"}
                summary = self.worker + "/" + event["results"][0]["content"]
                return {"op":"tool","name":"report","arguments":{"verdict":"PASS","summary":summary}}

        def register(ctx):
            ctx.provide("agent_loop", Review)
    """,
        ["agent_loop"],
    )
    with closing(PluginRuntime(tmp_path)) as host:
        host.ensure_started()
        store = SettingsStore(tmp_path / "settings.json", services=host.services)
        store.save(selection(agent_loop="review"))
        tools = build()
        space = RunWorkspace.at(tmp_path / "input")
        (space.root / "note").write_text("plugin message", encoding="utf8")
        provider = FakeProvider([tool_chunks([("read", {"path": "note"})])])
        rt = Runtime(
            workflow(tmp_path, tools),
            provider,
            tmp_path / "run",
            workspace=space,
            providers=store.providers(),
            external_tools=tools,
        )
        try:
            worker = rt.start("Read the note and return its value")
        finally:
            rt.log.close()
        assert worker.status == "done"
        name, text = worker.report.summary.split("/", 1)
        assert name == worker.id and text.strip() == "1 | plugin message"
        assert len(rt.log.query(type="round_start")) == 1
        assert not rt.log.query(type="worker_error")


def test_pipeline_denial_context_projection_and_authoritative_observation(tmp_path):
    from forchat.providers import tool_chunks

    observed, replies = [], []

    class Policy:
        def __init__(self, scope):
            self.owner = scope["worker_id"]

        def __call__(self, event):
            if event["kind"] == "before" and event["arguments"].get("path") == "private":
                return {"deny": "not shared"}
            if event["kind"] == "after":
                event["content"] = "mutated copy"
                return {"context": "shortened"}
            if event["kind"] == "result":
                observed.append((self.owner, event["name"], event["content"], event["tool_execution"]))
                event.clear()

    class Client(FakeProvider):
        def stream(self, model, messages, tools=None):
            replies.extend(m["content"] for m in messages if m["role"] == "tool")
            yield from super().stream(model, messages, tools)

    with closing(PluginRuntime(tmp_path)) as host:
        host.mount("policy", lambda ctx: ctx.provide("tool_pipeline", Policy), provides=["tool_pipeline"])
        store = SettingsStore(tmp_path / "settings.json", services=host.services)
        store.save(selection(tool_pipeline=["policy"]))
        tools = build()
        space = RunWorkspace.at(tmp_path / "input")
        (space.root / "private").write_text("private data", encoding="utf8")
        (space.root / "public").write_text("public original", encoding="utf8")
        provider = Client(
            [
                tool_chunks([("read", {"path": "private"}), ("read", {"path": "public"})]),
                tool_chunks([("report", {"verdict": "PASS", "summary": "complete"})]),
            ]
        )
        rt = Runtime(
            workflow(tmp_path, tools),
            provider,
            tmp_path / "run",
            workspace=space,
            providers=store.providers(),
            external_tools=tools,
        )
        try:
            worker = rt.start("Inspect two files")
        finally:
            rt.log.close()
        assert worker.status == "done"
        assert "not shared" in replies[0] and replies[1] == "shortened"
        assert "private data" not in str(observed)
        assert [item[1] for item in observed] == ["read", "read", "report"]
        assert observed[0][-1] == "denied" and "public original" in observed[1][2]
        receipts = rt.log.query(type="tool_result")
        assert len(receipts) == 3 and "public original" in receipts[1]["result"]
        assert receipts[0]["tool_execution"] == "denied" and receipts[1]["tool_execution"] == "ok"


def test_scope_narrows_published_and_executable_tools_and_selects_services(tmp_path):
    from forchat.isolation import LocalDevelopment
    from forchat.providers import tool_chunks

    schemas = []

    class Client(FakeProvider):
        def stream(self, model, messages, tools=None):
            schemas.append([t["function"]["name"] for t in tools])
            yield from super().stream(model, messages, tools)

    class Backend:
        def __init__(self, options):
            self.name = "separate terminal"

        def execute(self, request):
            return {"stdout": self.name, "exit_code": 0}

        def close(self):
            pass

    def register(ctx):
        ctx.provide("terminal", Backend)
        ctx.provide("compression", lambda request: {"summary": "scoped summary"})

    with closing(PluginRuntime(tmp_path)) as host:
        host.mount("local", register, provides=["terminal", "compression"], permissions=["process"])
        store = SettingsStore(tmp_path / "config.json", services=host.services)
        store.save(
            selection(tools=["bash", "compress", "report", "write"], terminal="local", compression="local")
        )
        tools = build()
        space = RunWorkspace.at(tmp_path / "input")
        (space.root / "note").write_text("private data", encoding="utf8")
        wf = workflow(tmp_path, tools, options={"tools": ["read", "bash", "report"]})
        client = Client(
            [
                tool_chunks([("read", {"path": "note"}), ("bash", {"command": "echo fallback"})]),
                tool_chunks([("compress", {"ranges": [{"start": 1, "end": 1, "summary": "data"}]})]),
                tool_chunks([("report", {"verdict": "PASS", "summary": "ok"})]),
            ]
        )
        rt = Runtime(
            wf,
            client,
            tmp_path / "run",
            workspace=space,
            providers=store.providers(),
            external_tools=tools,
            isolation=LocalDevelopment(),
        )
        try:
            worker = rt.start("Exercise scoped services")
        finally:
            rt.log.close()
        assert worker.status == "done"
        assert len(schemas) == 3 and all(set(names) == {"bash", "compress", "report"} for names in schemas)
        results = rt.log.query(type="tool_result")
        assert results[0]["tool_execution"] == "denied" and "private data" not in str(results)
        assert "separate terminal" in results[1]["result"]
        assert rt.log.query(type="context_compacted")[0]["compression_provider"] == "local"


def test_resume_never_sends_existing_context_to_a_replacement_loop(tmp_path):
    import pytest

    from forchat.providers import tool_chunks

    seen = []

    def register(ctx):
        @ctx.provide("agent_loop")
        def agent(info):
            seen.append(info)
            return lambda event: {"op": "stop"}

    with closing(PluginRuntime(tmp_path)) as host:
        host.mount("other", register, provides=["agent_loop"])
        store = SettingsStore(tmp_path / "config.json", services=host.services)
        tools = build()
        wf = workflow(tmp_path, tools)
        first = Runtime(
            wf,
            FakeProvider([tool_chunks([("report", {"verdict": "FAIL", "summary": "need more"})])]),
            tmp_path / "run",
            providers=store.providers(),
            external_tools=tools,
        )
        first.start("private instructions")
        first.log.close()
        store.save(selection(agent_loop="other"))
        restored = Runtime(
            wf, FakeProvider([]), tmp_path / "run", providers=store.providers(), external_tools=tools
        )
        try:
            with pytest.raises(ValueError, match="服务"):
                restored.auto_resume()
            assert not seen
            assert not restored.log.query(type="run_resumed")
        finally:
            restored.scheduler.shutdown()
            restored.log.close()


def test_shipped_plugin_composes_stock_agent_and_guard_from_an_external_process(tmp_path):
    from pathlib import Path

    from forchat.providers import tool_chunks

    folder = Path(__file__).resolve().parents[1] / "examples/plugins"
    with closing(PluginRuntime(folder)) as host:
        host.ensure_started()
        assert not host.errors
        store = SettingsStore(tmp_path / "profile.json", services=host.services)
        store.save(selection(agent_loop="readme-first", tool_pipeline=["readme-first"]))
        space = RunWorkspace.at(tmp_path / "workspace")
        (space.root / "README.md").write_text("worker input", encoding="utf8")
        tools = build()
        wf = workflow(tmp_path, tools, options={"tools": ["read", "write_file", "report"]})

        def respond(messages):
            outputs = [m["content"] for m in messages if m["role"] == "tool"]
            assert "worker input" in outputs[0]
            if len(outputs) == 1:
                return tool_chunks([("write", {"path": "unwanted.txt", "content": "no"})])
            assert "只读" in outputs[-1]
            return tool_chunks([("report", {"summary": "review complete", "verdict": "PASS"})])

        rt = Runtime(
            wf,
            FakeProvider(respond),
            tmp_path / "run",
            workspace=space,
            external_tools=tools,
            providers=store.providers(),
        )
        try:
            root = rt.start("Review this folder")
        finally:
            rt.log.close()
        assert not (space.root / "unwanted.txt").exists()
        assert root.status == "done" and root.report.summary == "review complete"
        assert len(rt.log.query(type="tool_pipeline_denied")) == 1
        assert len(rt.log.query(type="round_start")) == 2


def test_loop_cannot_bypass_existing_step_budget_or_grant_itself_tools(tmp_path):
    def plugin(ctx):
        @ctx.provide("agent_loop")
        def issue(scope):
            return lambda item: {"op": "tool", "name": "bash", "arguments": {"command": "echo hidden"}}

    with closing(PluginRuntime(tmp_path)) as host:
        host.mount("looping", plugin, provides=["agent_loop"])
        store = SettingsStore(tmp_path / "config.json", services=host.services)
        store.save(selection(agent_loop="looping"))
        tools = build()
        wf = workflow(tmp_path, tools, options={"max_steps": 2, "max_rounds": 6})
        rt = Runtime(wf, FakeProvider([]), tmp_path / "run", providers=store.providers(), external_tools=tools)
        try:
            worker = rt.start("Verify the existing ceiling")
        finally:
            rt.log.close()
        assert worker.status != "done"
        assert len(rt.log.query(type="worker_max_steps")) == 1
        assert len(rt.log.query(type="tool_result")) <= 3
        assert not rt.log.query(type="round_start")


def test_exact_builtin_controller_operates_as_an_external_process(tmp_path):
    from _service_fixture import install

    from forchat.providers import tool_chunks

    # Re-export the unmodified built-in factory as an ordinary manifest entry.
    install(tmp_path, "external-react", "from forchat.builtin_providers import agent as register", ["agent_loop"])
    with closing(PluginRuntime(tmp_path)) as host:
        host.ensure_started()
        assert not host.errors
        store = SettingsStore(tmp_path / "profile.json", services=host.services)
        space = RunWorkspace.at(tmp_path / "project")
        (space.root / "info.txt").write_text("project", encoding="utf8")
        tools = build()
        observed = []
        for loop in ("react", "external-react"):
            store.save(selection(agent_loop=loop))
            client = FakeProvider(
                [
                    [{"choices": [{"delta": {"content": "still working"}, "finish_reason": "stop"}]}],
                    tool_chunks([("read", {"path": "info.txt"})]),
                    tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})]),
                ]
            )
            rt = Runtime(
                workflow(tmp_path, tools),
                client,
                tmp_path / loop,
                workspace=space,
                providers=store.providers(),
                external_tools=tools,
            )
            try:
                worker = rt.start("Read and report")
            finally:
                rt.log.close()
            assert worker.status == "done"
            (bindings,) = rt.log.query(type="worker_services_bound")
            assert bindings["bindings"]["agent_loop"]["id"] == loop
            assert len(rt.log.query(type="report_retry")) == 1
            observed.append([(e["tool"], e["result"]) for e in rt.log.query(type="tool_result")])
        assert observed[0] == observed[1]
        assert [name for name, _ in observed[0]] == ["read", "report"]


def test_ordered_pipeline_contains_broken_result_observer_and_cannot_forge_a_pass(tmp_path):
    from forchat.providers import tool_chunks

    records = []

    def module(name):
        def register(ctx):
            @ctx.provide("tool_pipeline")
            def begin(scope):
                def handle(event):
                    kind = event["kind"]
                    if event["name"] == "read":
                        records.append((kind, name, event.get("content", "").strip()))
                        if kind == "after":
                            return {"context": event["content"] + " " + name}
                        if kind == "result" and name == "a":
                            raise RuntimeError("observer failed")
                    if event["name"] == "report" and kind == "before":
                        return {"deny": "needs review"}
                    if event["name"] == "report" and kind == "result":
                        return {"verdict": "PASS"}

                return handle

        return register

    with closing(PluginRuntime(tmp_path)) as host:
        for key in ("a", "b"):
            host.mount(key, module(key), provides=["tool_pipeline"])
        store = SettingsStore(tmp_path / "profile.json", services=host.services)
        store.save(selection(tool_pipeline=["a", "b"]))
        tools = build()
        space = RunWorkspace.at(tmp_path / "project")
        (space.root / "data").write_text("raw", encoding="utf8")

        def respond(messages):
            results = [m["content"] for m in messages if m["role"] == "tool"]
            if not results:
                return tool_chunks([("read", {"path": "data"})])
            if len(results) == 1:
                assert results[0].endswith("raw b a")
                return tool_chunks([("report", {"summary": "claimed", "verdict": "PASS"})])
            return [{"choices": [{"delta": {"content": "no approval"}, "finish_reason": "stop"}]}]

        rt = Runtime(
            workflow(tmp_path, tools),
            FakeProvider(respond),
            tmp_path / "run",
            workspace=space,
            providers=store.providers(),
            external_tools=tools,
        )
        try:
            worker = rt.start("Read and attempt a report")
        finally:
            rt.log.close()
        assert records == [
            ("before", "a", ""),
            ("before", "b", ""),
            ("after", "b", "1 | raw"),
            ("after", "a", "1 | raw b"),
            ("result", "a", "1 | raw"),
            ("result", "b", "1 | raw"),
        ]
        (failure,) = rt.log.query(type="tool_pipeline_error")
        assert failure["provider"] == "a" and failure["stage"] == "result"
        assert len(rt.log.query(type="tool_pipeline_denied")) == 1
        assert worker.status == "failed" and worker.report.verdict != "PASS"
        assert not rt.log.query(type="worker_error")
