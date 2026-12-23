"""Checked candidates and same-instance repair in a shared workspace."""
from __future__ import annotations

import hashlib
import json

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def _scope(name):
    return {
        "checks": [{"script": "verify.py", "args": [name]}],
        "candidate_files": [f"{name}.txt"],
        "baseline_files": [f"{name}.ref"],
    }


def _report(summary, **fields):
    return "report", {"summary": summary, "verdict": "PASS", **fields}


def test_parent_can_read_current_receipts_after_sibling_write_and_same_worker_repair(tmp_path):
    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "verify.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "n = sys.argv[1]\n"
        "assert Path(n + '.txt').read_bytes() == Path(n + '.ref').read_bytes()\n",
        encoding="utf-8",
    )
    for name in ("a", "b"):
        (ws.root / f"{name}.ref").write_text(f"{name}1", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "component-handoff", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate", "tools": ["spawn", "send_worker", "wait_workers",
                                                     "read_worker_report", "write_file", "report"],
                     "can_spawn": ["component"]},
            "component": {"role": "Build one item", "tools": ["write_file", "run_checks", "write_artifact", "report"]},
        },
    }, tmp_path, known_tools=set(tools))

    def spawn(name):
        return "spawn", {"template": "component", "task": name,
                         "paths": [f"{name}.txt", "verify.py"], "required_outputs": [f"{name}.txt"],
                         "check_scope": _scope(name)}

    def write_and_check(name, content):
        calls = [("write_file", {"path": f"{name}.txt", "content": content}),
                 ("run_checks", _scope(name)), ("write_artifact", {"name": "receipt.txt", "content": content})]
        if content == "a1":
            calls.append(("write_artifact", {"name": "initial-only.txt", "content": "first delivery"}))
        return tool_chunks([*calls, _report("a2 evidence " * 2000 if content == "a2" else content,
                                            include_check_receipt=True)])

    def read(wid):
        return "read_worker_report", {"worker_id": wid}

    a, b = "n002-component", "n003-component"
    gather = ("wait_workers", {"worker_ids": [a, b], "include_receipts": True})
    responder = TemplateResponder({
        "root": [
            tool_chunks([spawn("a"), ("wait_workers", {"worker_ids": [a]}), spawn("b"), gather, read(a), read(b)]),
            tool_chunks([("write_file", {"path": "a.ref", "content": "a2"}), gather, read(a), read(b)]),
            tool_chunks([("send_worker", {"worker_id": a, "message": "Repair a from its new a.ref."}),
                         ("wait_workers", {"worker_ids": [a]})]),
            tool_chunks([gather, read(a), read(b), _report("Current candidates verified")]),
        ],
        "component": [
            write_and_check("a", "a1"), write_and_check("b", "b1"),
            tool_chunks([("run_checks", _scope("a")), _report("An old receipt cannot certify this delivery")]),
            write_and_check("a", "a2"),
        ],
    })
    run_dir = tmp_path / "run"
    policy = Policy(ws.root)

    def guard(tool, raw, scope):
        problem = policy.check(tool, raw, scope)
        if problem or tool != "run_checks":
            return problem
        args = json.loads(raw)
        name = args["checks"][0]["args"][0]
        if args != _scope(name):
            return "检查必须声明同一组候选和基准"
        return None

    provider = FakeProvider(responder)
    runtime = Runtime(workflow, provider, run_dir, workspace=ws,
                      external_tools=tools, guard=guard)
    runtime.start("Build and verify a and b, then repair only a.")
    assert not (rejected := runtime.log.query(type="spawn_rejected")), rejected
    views = [json.loads(e["result"]) for e in runtime.log.iter_events("tools")
             if e["type"] == "tool_result" and e.get("tool") == "read_worker_report"]
    assert len(views) == 6
    b_receipt = views[1]["check_receipt"]
    assert b_receipt == views[3]["check_receipt"] == views[5]["check_receipt"]
    assert views[2].get("check_receipt") is None
    assert "不再匹配" in views[2]["check_receipt_note"]
    assert views[0]["check_receipt"]["delivery"] == 1 and views[4]["check_receipt"]["delivery"] == 2
    assert views[4]["check_receipt"]["candidate_files"] == {"a.txt": hashlib.sha256(b"a2").hexdigest()}
    assert views[4]["summary"] == ("a2 evidence " * 2000).strip()
    parent_views = [json.loads(message["content"]) for messages in provider.seen
                    for message in messages if message["role"] == "tool"
                    and message["content"].startswith(f'{{"worker_id": "{a}"')
                    and '"delivery": 2' in message["content"]]
    assert any(view.get("details_truncated") and view.get("check_receipt") == views[4]["check_receipt"]
               for view in parent_views)
    batches = [
        json.loads(e["result"].splitlines()[0].removeprefix("@@CHECK_RECEIPTS "))
        for e in runtime.log.iter_events("tools")
        if e["type"] == "tool_result" and e.get("tool") == "wait_workers"
        and e["result"].startswith("@@CHECK_RECEIPTS ")
    ]
    assert batches == [{a: views[0]["check_receipt"], b: b_receipt}, {b: b_receipt},
                       {a: views[4]["check_receipt"], b: b_receipt}]
    notices = [e["result"] for e in runtime.log.iter_events("tools") if e["type"] == "tool_result"
               and e.get("tool") == "wait_workers" and e["result"].startswith("@@CHECK_RECEIPTS ")]
    assert all("宿主已核验当前候选哈希" in notice for notice in notices)
    assert runtime.workers[a].delivery == 2 and runtime.workers[b].delivery == 1
    assert len(views[0]["artifacts"]) == 2 and len(views[4]["artifacts"]) == 1
    assert (runtime.dir / views[0]["artifacts"][0]).read_text(encoding="utf-8") == "a1"
    assert (runtime.dir / views[4]["artifacts"][0]).read_text(encoding="utf-8") == "a2"
    assert len(runtime.log.query(type="worker_created")) == 3
    assert any(e["reason"] == "checks" and e["worker_id"] == a
               for e in runtime.log.query(type="report_rejected"))

    restored = Runtime(workflow, FakeProvider([]), run_dir, workspace=ws, external_tools=tools,
                       guard=Policy(ws.root).check)
    try:
        root = restored.workers["n001-root"]

        def view(worker_id):
            result = restored._tool_read_worker_report(root, workflow.workers["root"], {"worker_id": worker_id})
            return json.loads(result)

        assert restored.workers[a].check_scope == _scope("a")
        assert restored.workers[a].artifacts == views[4]["artifacts"]
        assert restored.workers[a].report.to_dict()["check_receipt"] == views[4]["check_receipt"]
        assert view(a)["artifacts"] == views[4]["artifacts"]
        assert view(a)["check_receipt"] == views[4]["check_receipt"]
        assert view(b)["check_receipt"] == b_receipt
        (ws.root / "a.txt").write_text("changed outside the runtime", encoding="utf-8")
        assert view(a).get("check_receipt") is None
        assert view(b)["check_receipt"] == b_receipt
    finally:
        restored.scheduler.shutdown()
        restored.log.close()


def test_child_process_returns_checked_candidate_to_parent(tmp_path, monkeypatch):
    from forchat import exec as process_exec

    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "a.ref").write_text("a1", encoding="utf-8")
    (ws.root / "verify.py").write_text(
        "from pathlib import Path\n"
        "assert Path('a.txt').read_bytes() == Path('a.ref').read_bytes()\n",
        encoding="utf-8",
    )
    scope = _scope("a")
    script = tmp_path / "child.json"
    script.write_text(json.dumps([tool_chunks([
        ("write_file", {"path": "a.txt", "content": "a1"}),
        ("run_checks", scope), _report("a verified", include_check_receipt=True),
    ])]), encoding="utf-8")
    monkeypatch.setenv("FORCHAT_CHILD_SCRIPT", str(script))
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "scoped-process", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate", "can_spawn": ["component"],
                     "tools": ["spawn", "read_worker_report", "report"]},
            "component": {"role": "Build one item", "tools": ["write_file", "run_checks", "report"]},
        },
    }, tmp_path, known_tools=set(tools))
    provider = FakeProvider([tool_chunks([
        ("spawn", {"template": "component", "task": "a", "check_scope": scope, "wait": True}),
        ("read_worker_report", {"worker_id": "n002-component"}), _report("done"),
    ])])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws, external_tools=tools,
                      guard=Policy(ws.root).check, process_workers=True, spawn_process=process_exec.spawn)
    runtime.start("Verify a in the process worker.")
    view, = (json.loads(e["result"]) for e in runtime.log.iter_events("tools")
             if e["type"] == "tool_result" and e.get("tool") == "read_worker_report")
    assert view["verdict"] == "PASS"
    assert view["check_receipt"]["candidate_files"] == {"a.txt": hashlib.sha256(b"a1").hexdigest()}
    messages = runtime.load_worker_state("n002-component")["messages"]
    summary = messages[0]["content"].split("--- 宿主派发预检 ---", 1)[1].splitlines()[1]
    assert json.loads(summary) == {"inputs": {"a.ref": {}}, "checks_authorized": True}


def test_instance_scope_validates_references_and_preserves_template_authority(tmp_path):
    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "verify.py").write_text("pass\n", encoding="utf-8")
    (ws.root / "a.ref").write_text("a1", encoding="utf-8")
    tools = build()
    worker = {"role": "Build", "tools": ["run_checks", "report"]}
    workflow = WorkflowDef.from_dict({
        "name": "scope-preflight", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate", "can_spawn": ["component", "fixed"],
                     "tools": ["spawn_batch", "report"]},
            "component": worker,
            "fixed": {**worker, "require_checks": True, "check_scope": _scope("a")},
        },
    }, tmp_path, known_tools=set(tools))
    provider = FakeProvider([tool_chunks([
        ("spawn_batch", {"children": [
            {"template": "component", "task": "missing reference", "check_scope": _scope("b")},
            {"template": "component", "task": "checker outside grant", "check_scope": _scope("a"),
             "paths": ["a.txt"]},
            {"template": "component", "task": "different preflight check", "check_scope": _scope("a"),
             "required_checks": _scope("b")["checks"]},
            {"template": "fixed", "task": "template scope override", "check_scope": _scope("b")},
        ]}),
        ("report", {"verdict": "FAIL", "summary": "All invalid dispatches refused."}),
    ])])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws, external_tools=tools,
                      guard=Policy(ws.root).check)
    runtime.start("Do not allocate a child whose check scope cannot be honored.")
    rejected = runtime.log.query(type="spawn_rejected")
    assert [(event["reason"], event.get("path")) for event in rejected] == [
        ("input_unavailable", "b.ref"), ("check_unavailable", "verify.py"),
        ("invalid_check_scope", None), ("invalid_check_scope", None),
    ]
    assert len(runtime.workers) == 1


def test_template_scope_preflight_blocks_only_unready_children(tmp_path):
    ws = RunWorkspace.at(tmp_path / "workspace")
    for file in ("verify.py", "extra.py"):
        (ws.root / file).write_text("pass\n", encoding="utf-8")
    (ws.root / "a.ref").write_text("a1", encoding="utf-8")
    tools = build()
    worker = {"role": "Build", "tools": ["write_file", "run_checks", "report"], "require_checks": True}
    workflow = WorkflowDef.from_dict({
        "name": "template-preflight", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate", "can_spawn": ["fixed", "missing"],
                     "tools": ["spawn_batch", "report"]},
            "fixed": {**worker, "check_scope": _scope("a")},
            "missing": {**worker, "check_scope": _scope("b")},
        },
    }, tmp_path, known_tools=set(tools))
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks([
            ("spawn_batch", {"wait": True, "children": [
                {"template": "missing", "task": "reference absent"},
                {"template": "fixed", "task": "outside grant", "paths": ["a.txt"]},
                {"template": "fixed", "task": "ready", "paths": ["a.txt", "verify.py", "extra.py"],
                 "required_checks": [*_scope("a")["checks"], {"script": "extra.py"}]},
            ]}),
            _report("Collected"),
        ])],
        "fixed": [tool_chunks([
            ("write_file", {"path": "a.txt", "content": "a1"}),
            ("run_checks", _scope("a")), _report("a verified"),
        ])],
    }))
    policy = Policy(ws.root)

    def guard(tool, raw, scope):
        if problem := policy.check(tool, raw, scope):
            return problem
        if tool == "run_checks":
            args = json.loads(raw)
            if args["checks"][0]["script"] == "verify.py" and args != _scope("a"):
                return "检查必须声明候选和基准"
        return None

    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws, external_tools=tools, guard=guard)
    runtime.start("Run only ready children.")
    rejected = runtime.log.query(type="spawn_rejected")
    assert [(event["reason"], event.get("path")) for event in rejected] == [
        ("input_unavailable", "b.ref"), ("check_unavailable", "verify.py"),
    ]
    child, = (worker for worker in runtime.workers.values() if worker.parent_id)
    assert child.task == "ready" and child.status == "done" and child.check_scope is None
    assert child.dispatch_preflight["inputs"] == {"a.ref": {}}
    assert child.dispatch_preflight["checks"] == [*_scope("a")["checks"], {"script": "extra.py"}]


def test_template_check_scope_uses_the_private_child_workspace(tmp_path):
    ws = RunWorkspace.at(tmp_path / "workspace")
    seed = ws.worker_dir("n002-fixed")
    (seed / "verify.py").write_text("pass\n", encoding="utf-8")
    (seed / "a.ref").write_text("a1", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "private-check-scope", "entry": "root",
        "workers": {
            "root": {"role": "Coordinate", "can_spawn": ["fixed"], "tools": ["spawn", "report"]},
            "fixed": {"role": "Verify", "tools": ["write_file", "run_checks", "report"],
                      "require_checks": True, "check_scope": _scope("a")},
        },
    }, tmp_path, known_tools=set(tools))
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks([("spawn", {"template": "fixed", "task": "private check", "wait": True}),
                               _report("Collected")])],
        "fixed": [tool_chunks([("write_file", {"path": "a.txt", "content": "a1"}),
                                ("run_checks", _scope("a")), _report("a verified")])],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws, external_tools=tools,
                      guard=Policy(ws.root).check)
    runtime.start("Check the isolated workspace.")
    child = runtime.workers["n002-fixed"]
    assert not runtime.log.query(type="spawn_rejected")
    assert child.status == "done" and child.check_receipt.current()
    assert child.dispatch_preflight is None and (seed / "a.txt").read_text(encoding="utf-8") == "a1"
