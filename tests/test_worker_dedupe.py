"""Spawn dedupe regression: overlapping workers must not be created twice."""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Report, Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def test_spawn_dedupe_key() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["limits"]["max_concurrent"] = 4
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["root"]["tools"] = ["spawn", "report"]
    raw["workers"]["coder"]["hooks"] = {}
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)

    responder = TemplateResponder({
        "root": [
            tool_chunks([("spawn", {
                "template": "coder", "task": "same slice", "dedupe_key": "slice-1", "wait": False,
            })]),
            tool_chunks([("spawn", {
                "template": "coder", "task": "same slice", "dedupe_key": "slice-1", "wait": False,
            })]),
            tool_chunks([("report", {"verdict": "PASS", "summary": "dedupe checked"})]),
        ],
        "coder": [tool_chunks([("report", {"verdict": "PASS", "summary": "child done"})])],
    })
    entered, release = threading.Event(), threading.Event()
    root_rounds = [0]

    def synchronized(messages):
        if "模板 coder" in messages[0]["content"]:
            entered.set()
            assert release.wait(5)
        else:
            root_rounds[0] += 1
            if root_rounds[0] == 2:
                assert entered.wait(5)
            elif root_rounds[0] == 3:
                release.set()
        return responder(messages)

    runtime = Runtime(workflow, FakeProvider(synchronized), tmpdir())
    try:
        runtime.start("task")
    finally:
        release.set()

    assert runtime.log.query(type="spawn_deduplicated")
    assert len(runtime.workers) == 2, runtime.workers


def test_concurrent_dispatch_reserves_only_one_writer_after_preflight(tmp_path):
    from forchat.primitives import RunWorkspace

    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "ready.txt").write_text("ready", encoding="utf-8")
    def report(summary):
        return tool_chunks([("report", {"verdict": "PASS", "summary": summary})])
    workflow = WorkflowDef.from_dict({
        "name": "dispatch-race", "entry": "root", "limits": {"max_concurrent": 4, "shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "can_spawn": ["left", "right"], "tools": ["spawn_batch", "report"]},
            **{name: {"role": "dispatch a writer", "can_spawn": ["leaf"], "tools": ["spawn", "report"]}
               for name in ("left", "right")},
            "leaf": {"role": "write", "tools": ["report"]},
        },
    }, base_dir=tmp_path)
    spawn = [tool_chunks([("spawn", {"template": "leaf", "task": "one writer",
                                    "required_inputs": ["ready.txt"], "dedupe_key": "shared/file"})]),
             report("coordinator finished")]
    responder = TemplateResponder({
        "root": [tool_chunks([("spawn_batch", {"wait": True, "children": [
            {"template": "left", "task": "dispatch left"}, {"template": "right", "task": "dispatch right"},
        ]})]), report("root finished")],
        "left": spawn, "right": spawn, "leaf": [report("writer finished")] * 2,
    })
    simultaneous = threading.Barrier(2, timeout=5)
    release_writer = threading.Event()
    managers_finished = set()
    lock = threading.Lock()

    def guard(tool, _args, _scope):
        if tool == "read":
            simultaneous.wait()
        return None

    def respond(messages):
        chunks = responder(messages)
        system = messages[0]["content"]
        if "模板 leaf" in system:
            assert release_writer.wait(5)
        for name in ("left", "right"):
            if f"模板 {name}" in system and chunks is spawn[-1]:
                with lock:
                    managers_finished.add(name)
                    if len(managers_finished) == 2:
                        release_writer.set()
        return chunks

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=ws, guard=guard)
    runtime.start("two managers request the same active writer")
    assert len([w for w in runtime.workers.values() if w.template == "leaf"]) == 1
    assert len(runtime.log.query(type="spawn_deduplicated")) == 1


@pytest.mark.parametrize("custom_key", [None, "stable-slice-key"])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("finished", [False, True])
def test_recovery_keeps_spawn_identity(custom_key, legacy, finished):
    workflow = WorkflowDef.load(MINIMAL)
    directory = tmpdir()
    old = Runtime(workflow, FakeProvider([]), directory)
    root = old._create_worker("root", "parent", None, 0)
    old._root_id = root.id
    root.status = "running"
    old._submit = lambda *_args, **_kwargs: None
    args = {"template": "coder", "task": "the original active slice", "wait": False}
    if custom_key:
        args["dedupe_key"] = custom_key
    old._execute_tool(root, workflow.workers["root"],
                      {"name": "spawn", "arguments": json.dumps(args)}, [])
    child = next(item for item in old.workers.values() if item.parent_id == root.id)
    if finished:
        child.status = "done"
        child.report = Report(worker_id=child.id, status="done", summary="initial task complete")
        old.log.append("worker_done", worker_id=child.id, delivery=1, status="done",
                       budget=child.budget.snapshot())
        old.log.append("report", worker_id=child.id, delivery=1, report=child.report.to_dict())
    old._save_worker_state(root, old._initial_messages(root, workflow.workers["root"]), 1, False)
    old._save_worker_state(child, old._initial_messages(child, workflow.workers["coder"]), 1, False)
    old.scheduler.shutdown()
    old.log.close()
    if legacy:
        events_path = directory / "events.jsonl"
        records = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
        for record in records:
            if record["type"] == "worker_created":
                record.pop("dedupe_key", None)
        events_path.write_text("\n".join(json.dumps(row) for row in records) + "\n", encoding="utf-8")

    restored = Runtime(workflow, FakeProvider([]), directory)
    try:
        restored._submit = lambda *_args, **_kwargs: None
        if finished:
            restored._run_active = True
            restored.workers[root.id].status = "running"
            assert restored.post_message(child.id, "a different follow-up task", sender=root.id)
        else:
            restored.workers[child.id].status = "queued"  # auto_resume admits original children first.
        result = restored._tool_spawn(restored.workers[root.id], workflow.workers["root"], args)
        assert "重复派发" in result and child.id in result, result
        assert len(restored.workers) == 2
    finally:
        restored.scheduler.shutdown()
        restored.log.close()


def main() -> int:
    return run("worker 防重叠自检", [("dedupe_key", test_spawn_dedupe_key)])


if __name__ == "__main__":
    raise SystemExit(main())
