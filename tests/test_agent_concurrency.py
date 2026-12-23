"""Two independently driven Workers must actually rendezvous inside isolated Git worktrees."""

from contextlib import closing
from pathlib import Path
from threading import Barrier, Lock
from time import perf_counter

from _service_fixture import install

from forchat.isolation import LocalDevelopment, workspace
from forchat.plugin_runtime import PluginRuntime
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.settings_store import SettingsStore
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

PLUGIN = """
def register(ctx):
    @ctx.provide("agent_loop", label="Independent controller")
    class Controller:
        def __init__(self, scope):
            self.scope = scope
            # A local change to the received scope must not grant a capability.
            scope["tools"].append("bash")
            self.steps = iter([("bash", {"command":"echo unauthorized"}),
                               ("write", {"path":"answer.txt","content":"beta"}),
                               ("rendezvous",{}), ("read",{"path":"answer.txt"})])

        def __call__(self, event):
            if event["kind"]=="tools" and event["results"][0]["name"]=="bash":
                assert event["results"][0]["tool_execution"]=="denied"
            step = next(self.steps, None)
            if not step:
                last = event["results"][0]["content"]
                step = ("report", {"verdict":"PASS","summary":last})
            return {"op":"tool","name":step[0],"arguments":step[1]}

    @ctx.provide("tool_pipeline")
    class Counter:
        def __init__(self, scope):
            self.key = scope["scope_id"]
            self.worker = scope["worker_id"]
            self.count = 0

        def __call__(self, event):
            if event["kind"]=="after" and event["name"]=="read":
                return {"context": self.worker + " read " + event["content"].strip()}
            if event["kind"]=="result":
                self.count += 1

        def close(self):
            ctx.emit("released", {"key":self.key,"worker":self.worker,"count":self.count})
"""


def definition(tmp_path, tools):
    leaf = {
        "tools": ["write_file", "rendezvous", "read", "bash", "report"],
        "explicit_tools": True,
        "max_rounds": 10,
    }
    return WorkflowDef.from_dict(
        {
            "name": "duo",
            "entry": "root",
            "limits": {"shared_workspace": False, "max_wall_seconds": 60},
            "workers": {
                "root": {
                    "role": "Assign the work.",
                    "tools": ["spawn_batch", "report"],
                    "can_spawn": ["alpha", "beta"],
                    "max_rounds": 6,
                },
                "alpha": {**leaf, "role": "First isolated file"},
                "beta": {**leaf, "role": "Second isolated file"},
            },
        },
        base_dir=tmp_path,
        known_tools=set(tools),
    )


def model():
    children = [{"template": key, "task": "write " + key} for key in ("alpha", "beta")]
    return FakeProvider(
        TemplateResponder(
            {
                "root": [
                    tool_chunks([("spawn_batch", {"children": children, "wait": True})]),
                    tool_chunks([("report", {"summary": "observed both", "verdict": "PASS"})]),
                ],
                "alpha": [
                    tool_chunks([("write", {"path": "answer.txt", "content": "alpha"})]),
                    tool_chunks([("rendezvous", {})]),
                    tool_chunks([("read", {"path": "answer.txt"})]),
                    tool_chunks([("report", {"summary": "alpha delivered", "verdict": "PASS"})]),
                ],
            }
        )
    )


def run_duo(tmp_path):
    project = RunWorkspace.at(tmp_path / "project")
    initialize_snapshot_repository(project.root, empty=True)
    plugins = tmp_path / "plugins"
    install(plugins, "alternate", PLUGIN, ["agent_loop", "tool_pipeline"])
    lock, gate, arrivals = Lock(), Barrier(2, timeout=15), {}

    def meet(raw):
        folder = workspace()
        with lock:
            arrivals[folder.name] = {
                "arrived": perf_counter(),
                "value": (folder / "answer.txt").read_text("utf-8"),
            }
        gate.wait()
        arrivals[folder.name]["left"] = perf_counter()
        return "both entered"

    with closing(PluginRuntime(plugins)) as host:
        host.ensure_started()
        assert not host.errors, host.snapshot()
        store = SettingsStore(tmp_path / "profile.json", services=host.services)
        store.save(
            {
                "worker_services": {
                    "templates": {
                        "duo": {
                            "alpha": {"tool_pipeline": ["alternate"]},
                            "beta": {
                                "agent_loop": "alternate",
                                "tools": ["write", "read", "report", "rendezvous"],
                                "tool_pipeline": ["alternate"],
                            },
                        }
                    }
                }
            }
        )
        tools = build()
        tools["rendezvous"] = (
            {
                "type": "function",
                "function": {
                    "name": "rendezvous",
                    "description": "join",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            meet,
        )
        wf = definition(tmp_path, tools)
        rt = Runtime(
            wf,
            model(),
            tmp_path / "run",
            workspace=project,
            providers=store.providers(workflow=wf),
            max_concurrent=3,
            external_tools=tools,
            isolation=LocalDevelopment(),
            worktree_factory=GitWorktreeFactory(project.root, tmp_path / "trees"),
        )
        try:
            rt.start("Two independent files")
        finally:
            rt.log.close()
        released = [item["payload"] for item in host.hosts["alternate"].events if item["kind"] == "released"]
        return rt, arrivals, released


def test_simultaneous_workers_have_distinct_loops_files_permissions_and_plugin_state(tmp_path):
    from forchat.primitives.replay import Replay

    rt, arrivals, released = run_duo(tmp_path)
    assert len(arrivals) == 2 and all("left" in item for item in arrivals.values()), arrivals
    assert max(item["arrived"] for item in arrivals.values()) <= min(
        item["left"] for item in arrivals.values()
    )
    workers = {w.template: w for w in rt.workers.values()}
    assert set(workers) == {"root", "alpha", "beta"}
    assert all(w.status == "done" for w in workers.values()), [w.report for w in workers.values()]
    scopes = {e["worker_id"]: e for e in rt.log.query(type="worker_services_bound")}
    assert len({s["scope_id"] for s in scopes.values()}) == 3
    graph = {node["id"]: node for node in Replay(rt.log).graph()["nodes"]}
    for template, loop, count in (("alpha", "react", 4), ("beta", "alternate", 5)):
        worker = workers[template]
        scope = scopes[worker.id]
        assert scope["bindings"]["agent_loop"]["id"] == loop
        assert graph[worker.id]["executionScope"] == {
            "id": scope["scope_id"],
            "loop": loop,
            "pipeline": ["alternate"],
            "tools": scope["tools"],
            "terminal": scope["bindings"]["terminal"]["id"],
            "compression": "standard",
            "released": True,
        }
        assert ("bash" in scope["tools"]) == (template == "alpha")
        assert (Path(worker.workspace_path) / "answer.txt").read_text("utf8") == template
        assert {"key": scope["scope_id"], "worker": worker.id, "count": count} in released
        assert [
            e["scope_id"]
            for e in rt.log.query(type="worker_services_released")
            if e["worker_id"] == worker.id
        ] == [scope["scope_id"]]
    assert "read 1 | beta" in workers["beta"].report.summary
    assert not (tmp_path / "project" / "answer.txt").exists()
    assert not rt.log.query(type="tool_pipeline_error")
    joins = [e for e in rt.log.query(type="tool_result") if e["tool"] == "rendezvous"]
    assert len(joins) == 2
    assert all(e["tool_execution"] == "ok" and e["action_result"] == "unknown" for e in joins)


def test_stopping_one_worker_in_a_shared_plugin_does_not_interrupt_its_sibling(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    plugins = tmp_path / "extensions"
    install(
        plugins,
        "pair",
        """
        import threading, time
        def register(ctx):
            together = threading.Barrier(2,timeout=5)
            stopped = threading.Event()

            @ctx.provide("agent_loop")
            class Paired:
                def __init__(self, scope):
                    self.worker, self.role = scope["worker_id"],scope["template"]
                    together.wait()  # Initialization must not hold a plugin-wide lock.

                def __call__(self, event):
                    return self.invoke_with_cancel(event,lambda:False)

                def invoke_with_cancel(self, event, cancelled):
                    together.wait()
                    if self.role=="alpha":
                        ctx.emit("waiting", {"id":self.worker})
                        end = time.monotonic()+8
                        while not cancelled() and time.monotonic()<end:
                            time.sleep(.01)
                        if cancelled():
                            stopped.set()
                        return {"op":"stop"}
                    assert stopped.wait(10) and not cancelled()
                    return {"op":"tool","name":"report","arguments":{"summary":"sibling active","verdict":"PASS"}}

                def close(self):
                    ctx.emit("released", {"id":self.worker})
    """,
        ["agent_loop"],
    )
    with closing(PluginRuntime(plugins)) as host:
        host.ensure_started()
        pair = host.hosts["pair"]
        store = SettingsStore(tmp_path / "profile.json", services=host.services)
        store.save(
            {
                "worker_services": {
                    "templates": {"duo": {role: {"agent_loop": "pair"} for role in ("alpha", "beta")}}
                }
            }
        )
        tools = build()
        tools["rendezvous"] = (
            {"type": "function", "function": {"name": "rendezvous", "parameters": {}}},
            str,
        )
        rt = Runtime(
            definition(tmp_path, tools),
            model(),
            tmp_path / "run",
            external_tools=tools,
            max_concurrent=3,
            providers=store.providers(),
            workspace=RunWorkspace.at(tmp_path / "project"),
        )
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(rt.start, "Simultaneous activations in a single process")
            end = monotonic() + 12
            try:
                while not any(e["kind"] == "waiting" for e in list(pair.events)):
                    assert monotonic() < end and not pending.done(), rt.log.query(type="worker_error")
                    sleep(0.02)
                worker_id = next(e["payload"]["id"] for e in list(pair.events) if e["kind"] == "waiting")
                assert rt.force_stop(worker_id)
                pending.result(timeout=14)
            finally:
                if not pending.done():
                    rt.stop_all()
        workers = {w.template: w for w in rt.workers.values()}
        assert workers["alpha"].status == "killed"
        assert workers["beta"].status == "done" and workers["beta"].report.summary == "sibling active"
        assert host.hosts["pair"] is pair and pair.status() == "running"
        assert sorted(item["payload"]["id"] for item in pair.events if item["kind"] == "released") == sorted(
            [workers["alpha"].id, workers["beta"].id]
        )
        assert not rt.log.query(type="worker_error")


def test_one_model_route_gives_siblings_independent_sessions(tmp_path):
    class Counter:
        def __init__(self, profile):
            self.calls = 0

        def stream(self, model, messages, tools=None):
            self.calls += 1
            if "模板 root" in messages[0]["content"] and self.calls == 1:
                children = [{"template": key, "task": key} for key in ("alpha", "beta")]
                yield from tool_chunks([("spawn_batch", {"wait": True, "children": children})])
                return
            yield from tool_chunks([("report", {"verdict": "PASS", "summary": f"client call {self.calls}"})])

    with closing(PluginRuntime(tmp_path)) as host:
        host.mount("counter", lambda ctx: ctx.provide("model", Counter, models=["count"]), provides=["model"])
        store = SettingsStore(tmp_path / "config.json", services=host.services)
        store.save(
            {"worker_models": {"default": "counter:count", "allowed": ["counter:count"], "templates": {}}}
        )
        tools = build()
        tools["rendezvous"] = (
            {"type": "function", "function": {"name": "rendezvous", "parameters": {}}},
            str,
        )
        wf = definition(tmp_path, tools)
        models = store.run_models(wf)
        rt = Runtime(
            wf,
            models.select("root").provider,
            tmp_path / "run",
            external_tools=tools,
            max_concurrent=3,
            providers=store.providers(),
            workspace=RunWorkspace.at(tmp_path / "project"),
        )
        rt.worker_models = models
        rt.start("Use one model without sharing mutable client state")
        reports = {w.template: w.report.summary for w in rt.workers.values()}
        assert reports == {"root": "client call 2", "alpha": "client call 1", "beta": "client call 1"}
