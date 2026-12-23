"""Claims run through the same Worker tool surface, evidence and replay as directed work."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_requirement_driven import _dispatch, _responder, _scenario
from test_requirement_plan import _specs, _workflow

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace
from forchat.primitives.replay import Replay
from forchat.providers import FakeProvider
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def _runtime(folder, scripts=None):
    root = folder / "project"
    if not root.exists():
        root.mkdir()
        initialize_snapshot_repository(root, empty=True)
    return Runtime(
        _workflow(),
        FakeProvider(_responder(scripts) if scripts else []),
        folder / "events",
        external_tools=build(),
        workspace=RunWorkspace.at(root),
        guard=Policy(root).check,
        worktree_factory=GitWorktreeFactory(root, root / ".worktrees" / "test"),
    )


def _invoke(rt, who, name, **args):
    return rt._execute_tool(
        who,
        rt.wf.workers[who.template],
        {"name": name, "id": f"{name}-{who.id}", "arguments": json.dumps(args)},
        [],
    )


def _publisher(rt):
    root = rt._create_worker("root", "Build", None, 0)
    rt._root_id = root.id
    rt._bind_worker_workspace(root)
    return root


def _close(rt):
    rt.scheduler.shutdown()
    rt.log.close()


@pytest.mark.parametrize("dependent", [False, True])
def test_claim_then_delegate_then_integrate_and_sign_independently(tmp_path, dependent):
    script = _scenario(False)
    for wid in ("n001-root", "n002-work"):
        for commands in script[wid]:
            for i, (name, params) in enumerate(commands):
                if name == "spawn_batch" and params["children"][0].get("template") == "work":
                    for item in params["children"]:
                        item.pop("template")
                    params["pool"] = ["work"] * len(params["children"])
                    params["children"].reverse()
                    if wid == "n001-root":
                        params["mode"] = "develop"
                    elif dependent:
                        params["children"][0]["after"] = ["count"]
                    commands[i] = ("dispatch", params)
    if dependent:
        script["n002-work"][1:2] = [[("wait", {"until": "all"})], [("wait", {"until": "all"})]]
    for who, choice in [("n002-work", "summary"), ("n003-work", "count"), ("n004-work", "total")]:
        script[who].insert(0, [("board", {"action": "claim", "choices": [choice]})])
    rt = _runtime(tmp_path, script)
    try:
        root = rt.start("Complete the summary.")
        assert root.report and root.report.verdict == "PASS", rt.log.query(type="worker_error")
        assert len(rt.log.query(type="board_published")) == 2
        assert len(rt.log.query(type="task_claimed")) == 3
        assert len(rt.log.query(type="slice_merged")) == 3
        assert len(rt.workers) == 5 and rt.workers["n005-reviewer"].report.verdict == "PASS"
        if dependent:
            first = next(e for e in rt.log.query(type="slice_merged") if e["owner"] == "n003-work")
            assert first["ts"] < rt.log.query(type="worker_created", worker_id="n004-work")[0]["ts"]
        assert not rt.log.query(type="tool_error")
        assert not rt.log.query(type="spawn_rejected")
        from forchat.primitives.worker_events import project_worker_events
        from forchat.run_workspace import RunWorkspaceIndex

        filtered = project_worker_events(rt.log.query(worker_id="n003-work"))
        assert filtered.workers["n003-work"]["task"] == "count"
        graph = Replay(rt.log).graph()
        snapshot = RunWorkspaceIndex().graph(rt.dir, "finished", True, None)
        assert snapshot["board"] == graph["board"]
        assert len([p for p in snapshot["timeline"] if p["type"] == "task_claimed"]) == 3
        assert graph["workCounts"] == {"product": 4, "inspection": 1}
        assert {c["state"] for c in graph["board"]} == {"merged"}
        assert {n["id"]: n.get("workId") for n in graph["nodes"]}["n003-work"] == "root/summary/count"
        assert "count" in next(n["workTitle"] for n in graph["nodes"] if n["id"] == "n003-work")
    finally:
        rt.log.close()
    other = _runtime(tmp_path)
    try:
        assert other._spawn_keys["owner:root/summary/count"] == "n003-work"
        assert other.workers["n003-work"].task == "count"
        assert other.workers["n004-work"].dispatch_preflight["work_id"] == "root/summary/total"
    finally:
        _close(other)


def test_claim_is_a_worker_choice_atomic_and_local_to_one_board(tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    root = _publisher(rt)
    children = [_dispatch("one"), _dispatch("two")]
    try:
        assert "pool" in _specs(rt, root)["dispatch"]["properties"]
        result = _invoke(rt, root, "dispatch", pool=["work", "page"], children=children, shared="one contract")
        assert len(rt.workers) == 3, result
        a, b = list(rt.workers.values())[1:]
        assert all("work_id" not in w.dispatch_preflight for w in (a, b))
        assert a.dispatch_preflight["slice_checkout"] != b.dispatch_preflight["slice_checkout"]
        assert all("one" in str(rt._initial_messages(w, rt.wf.workers[w.template])) for w in (a, b))
        assert "认领" in _invoke(rt, a, "write", path="early", content="no")
        assert not list(rt.workspace.root.rglob("early"))
        assert _invoke(rt, root, "board", action="claim", choices=["one"]).startswith("错误")
        assert _invoke(rt, a, "board", action="claim", choices=["two"], revision=9).startswith("错误")
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda w: _invoke(rt, w, "board", action="claim", choices=["two"]), [a, b]))
        entries = rt.log.query(type="task_claimed")
        assert len(entries) == 1
        winner = rt.workers[entries[0]["worker_id"]]
        other = b if a is winner else a
        assert winner.dispatch_preflight["work_id"] == "root/two"
        assert "work_id" not in other.dispatch_preflight
        _invoke(rt, winner, "board", action="claim", choices=["one"])
        _invoke(rt, other, "board", action="claim", choices=["two", "one"])
        assert len(rt.log.query(type="task_claimed")) == 2
        assert other.dispatch_preflight["work_id"] == "root/one"
        assert other.dispatch_preflight["acceptance_cases"] == children[0]["acceptance_cases"]
        assert winner.dispatch_preflight["work_id"] == "root/two"
        assert _invoke(rt, other, "board", action="list").count("root/two") >= 1
        _invoke(rt, root, "dispatch", pool=["work", "page"], children=children, shared="one contract")
        assert len(rt.workers) == 3
    finally:
        _close(rt)


def test_blocked_items_and_invalid_batches_never_create_phantom_work(tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    root = _publisher(rt)
    try:
        children = [{**_dispatch("one"), "after": ["two"]}, {**_dispatch("two"), "after": ["one"]}]
        assert "循环" in _invoke(rt, root, "dispatch", pool=["work"], children=children)
        assert len(rt.workers) == 1 and not rt.log.query(type="board_published")
        children[0].pop("after")
        _invoke(rt, root, "dispatch", pool=["work", "work"], children=children)
        assert len(rt.workers) == 2
        a = rt.workers["n002-work"]
        _invoke(rt, a, "board", action="claim", choices=["two"])
        assert "work_id" not in a.dispatch_preflight
        assert not rt.log.query(type="task_claimed")
    finally:
        _close(rt)


def test_slot_reuse_after_success_and_no_repeat_after_failed_claim(tmp_path, monkeypatch):
    from forchat.workflows.board_dispatch import fill

    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    parent = _publisher(rt)
    tpl = rt.wf.workers[parent.template]
    try:
        requested = [
            {**_dispatch("left"), "write_scopes": ["shared"]},
            {**_dispatch("right"), "write_scopes": ["shared/part"]},
        ]
        _invoke(rt, parent, "dispatch", pool=["work"], children=requested)
        assert len(rt.workers) == 2
        first = rt.workers["n002-work"]
        assert "共享路径" in _invoke(rt, first, "board", action="claim", choices=["right"])
        assert fill(rt, parent, tpl)[0] == []
        first.status = "done"
        assert fill(rt, parent, tpl)[0] == ["n003-work"]
        second = rt.workers["n003-work"]
        second.status = "failed"
        assert fill(rt, parent, tpl)[0] == []
        assert len(rt.workers) == 3
        assert rt._board.open_for(parent.id)[0]["id"] == "root/left"
    finally:
        _close(rt)


def test_recovery_keeps_claim_and_marks_orphaned_command_interrupted(tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    try:
        parent = _publisher(rt)
        _invoke(rt, parent, "dispatch", mode="develop", children=[_dispatch("one")])
        w = rt.workers["n002-work"]
        rt.log.append("worker_started", worker_id=w.id, delivery=1)
        rt._save_worker_state(w, [{"role": "user", "content": "Choose"}], 0, False)
        _invoke(rt, w, "board", action="claim", choices=["one"])
        rt.log.append(
            "background_started", worker_id=w.id, delivery=1, tool="bash", job_id="job-ab12", tool_call_id="cmd"
        )
    finally:
        _close(rt)
    restored = _runtime(tmp_path)
    try:
        worker = restored.workers["n002-work"]
        assert worker.task == "one" and worker.dispatch_preflight["work_id"] == "root/one"
        assert restored._spawn_keys["owner:root/one"] == worker.id
        unread = restored._drain_mailbox(worker.id)
        assert any("job-ab12" in item["text"] and "中断" in item["text"] for item in unread)
        restored.log.append("run_resumed")
        assert Replay(restored.log).graph()["backgroundJobs"][0]["state"] == "interrupted"
    finally:
        _close(restored)


@pytest.mark.parametrize("updated", ["same", "new_check", "invalidated", "not_merged", "new_delivery"])
def test_resume_preserves_only_the_current_merged_board_signature(tmp_path, updated):
    from forchat.primitives.run_delivery import RunDeliveryProjection
    from forchat.primitives.worker_events import project_worker_events

    events = []

    def emit(kind, worker="dev", **args):
        events.append(dict(type=kind, ts=len(events) + 1, worker_id=worker, **args))

    receipt = {
        "delivery": 1,
        "baseline": "signed",
        "checks": [{"name": "Check", "script": "test.py"}],
        "candidate_files": {"main.py": "known"},
    }
    emit("worker_created", "lead", parent=None, template="lead")
    emit("board_published", "lead", batch="b", cards=[{"id": "root/card"}])
    emit("worker_created", parent="lead", template="work", dispatch_preflight={"board_batch": "b"})
    emit("worker_started", delivery=1)
    emit("task_claimed", work_id="root/card", revision=2, task="Done", binding={"work_id": "root/card"})
    emit("checks_result", delivery=1, passed=True, receipt=receipt)
    emit("worker_done", delivery=1, status="done", reported=True)
    emit("report", delivery=1, report={"verdict": "PASS", "check_receipt": receipt, "artifacts": ["old.txt"]})
    if updated != "not_merged":
        emit("slice_merged", "lead", owner="dev", owner_delivery=1)
    emit("run_finished", None, status="failed")
    emit("run_resumed", None, root="lead")
    emit("worker_resumed", "lead", delivery=1)
    if updated == "new_check":
        emit("checks_result", delivery=1, passed=True, receipt={**receipt, "baseline": "different"})
    elif updated == "invalidated":
        emit("checks_invalidated", delivery=1)
    elif updated == "new_delivery":
        emit("worker_followup_requested", delivery=2)
    projection = RunDeliveryProjection()
    for e in events:
        projection.apply(e)
    data = projection.result(project_worker_events(events), tmp_path)
    assert not data["files"] and not data.get("verdict")
    assert [r["status"] for r in data["checks"]] == dict(
        same=["signed"],
        new_check=["passed"],
        invalidated=["invalidated"],
        not_merged=["passed"],
        new_delivery=[],
    )[updated]


def test_unscoped_wait_any_acknowledges_a_partial_once_but_never_swallows_the_retry(tmp_path):
    from forchat.primitives.types import Report, WorkerInstance
    from forchat.workflows.model_tools import wait_args

    rt = _runtime(tmp_path)
    try:
        parent = _publisher(rt)
        template = rt.wf.workers[parent.template]
        earlier = WorkerInstance("old", "work", "Verify", parent_id=parent.id, status="failed")
        earlier.report = Report(earlier.id, "failed", "Dependency not available", verdict="FAIL")
        active = WorkerInstance("next", "work", "Implement", parent_id=parent.id, status="running")
        rt.workers.update({w.id: w for w in (earlier, active)})

        def targets(**extra):
            args = wait_args(rt, parent, template, {"until": "any", **extra})
            return set(args.get("worker_ids", [earlier.id, active.id]))

        assert targets() == {"old", "next"}
        reply = rt._tool_wait_workers(parent, template, {"worker_ids": [earlier.id], "include_receipts": True})
        assert "Dependency not available" in str(reply)
        assert targets() == {"next"}
        assert targets(worker_ids=["old"]) == {"old"}
        assert targets(until="all") == {"old", "next"}
        assert not rt.log.query(type="slice_merged")
        assert not rt.log.query(type="slice_reconciled")
        assert earlier.report.verdict == "FAIL"
        earlier.status = "running"
        assert targets() == {"old", "next"}
        earlier.status = "failed"
        earlier.delivery += 1
        assert targets() == {"old", "next"}
        earlier.delivery -= 1
        parent.delivery += 1
        assert targets() == {"old", "next"}
    finally:
        _close(rt)
