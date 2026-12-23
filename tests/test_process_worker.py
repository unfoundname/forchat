"""整 worker 进程化自检：叶子 worker 在子进程里跑，stop 能直接 kill。"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat import exec as exec_mod
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.check_receipt import published_check_receipt_view
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def _script_file(chunks_per_call: list[list[dict]]) -> Path:
    path = tmpdir() / "child_script.json"
    path.write_text(json.dumps(chunks_per_call, ensure_ascii=False), encoding="utf-8")
    os.environ["FORCHAT_CHILD_SCRIPT"] = str(path)
    return path


def test_leaf_worker_runs_in_subprocess() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["spawn", "report"]
    raw["workers"]["root"]["can_spawn"] = ["coder"]
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["root"]["skills"] = ["coordination"]
    raw["workers"]["coder"]["tools"] = ["read", "report"]
    raw["workers"]["coder"]["hooks"] = {}
    raw["workers"]["coder"]["skills"] = ["delivery"]
    workflow = WorkflowDef.from_dict(
        raw, base_dir=MINIMAL.parent, known_tools={"read"}
    )

    _script_file([
        tool_chunks([("read", {"path": "README.md", "limit": 3})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "子进程完成"})]),
    ])
    parent = FakeProvider(
        TemplateResponder(
            {
                "root": [
                    tool_chunks([("spawn", {"template": "coder", "task": "子任务"})]),
                    tool_chunks([("report", {"verdict": "PASS", "summary": "根完成"})]),
                ]
            }
        )
    )
    run_dir = tmpdir()
    catalog = tmpdir() / "skills"
    (catalog / "delivery").mkdir(parents=True)
    (catalog / "delivery" / "SKILL.md").write_text("new unconfirmed revision", encoding="utf-8")
    try:
        skills = {"coordination": "root-only fixture instructions", "delivery": "pinned process instructions"}
        runtime = Runtime(workflow, parent, run_dir, process_workers=True, spawn_process=exec_mod.spawn,
                          skill_loader=skills.get)
        with patch.dict(os.environ, {"FORCHAT_SKILLS": str(catalog)}):
            root = runtime.start("任务")
    finally:
        os.environ.pop("FORCHAT_CHILD_SCRIPT", None)

    coder = runtime.workers["n002-coder"]
    detail = runtime.log.query(type="worker_error")
    assert coder.status == "done", (coder.status, coder.report, detail)
    assert coder.report.summary == "子进程完成"
    assert (run_dir / "workers" / "n002-coder.result.json").is_file()
    assert root.status == "done"
    child_prompt = runtime.load_worker_state(coder.id)["messages"][0]["content"]
    assert skills["delivery"] in child_prompt and skills["coordination"] not in child_prompt
    assert "new unconfirmed revision" not in child_prompt
    assert runtime._worker_payload(coder)["skill_bodies"] == {"delivery": skills["delivery"]}
    # 子进程写的事件也在同一条流里
    assert runtime.log.query(type="worker_done", worker_id="n002-coder")


def test_process_worker_can_be_hard_killed() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["spawn", "wait_workers", "stop_worker", "report"]
    raw["workers"]["root"]["can_spawn"] = ["coder"]
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["coder"]["tools"] = ["report"]
    raw["workers"]["coder"]["hooks"] = {}
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)

    long_stream = [{"choices": [{"delta": {"content": "x"}}]} for _ in range(300)]
    long_stream.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    _script_file([long_stream])
    os.environ["FORCHAT_CHILD_DELAY"] = "0.05"
    parent = FakeProvider(
        TemplateResponder(
            {
                "root": [
                    tool_chunks([
                        ("spawn", {"template": "coder", "task": "长任务", "wait": False}),
                        ("stop_worker", {"worker_id": "n002-coder"}),
                    ]),
                    tool_chunks([("wait_workers", {"timeout_seconds": 20})]),
                    tool_chunks([("report", {"verdict": "PASS", "summary": "已叫停"})]),
                ]
            }
        )
    )
    run_dir = tmpdir()
    started = time.time()
    try:
        runtime = Runtime(workflow, parent, run_dir, process_workers=True, spawn_process=exec_mod.spawn)
        runtime.start("任务")
    finally:
        os.environ.pop("FORCHAT_CHILD_SCRIPT", None)
        os.environ.pop("FORCHAT_CHILD_DELAY", None)

    elapsed = time.time() - started
    coder = runtime.workers["n002-coder"]
    assert coder.status == "killed", coder.status
    assert elapsed < 8, elapsed


def test_process_worker_uses_shared_code_graph_in_its_workspace() -> None:
    search = "mcp__code_graph__find_symbol"
    other = "mcp__unconfigured_fixture__lookup"
    run_dir = tmpdir()
    workspace = RunWorkspace.at(run_dir / "workspace")
    source = workspace.root / "feature.py"
    source.write_text("def graph_fixture_inside(): pass\n", encoding="utf-8")
    outside = run_dir / source.name
    outside.write_text("def graph_fixture_outside(): pass\n", encoding="utf-8")
    definition = WorkflowDef.from_dict({
        "name": "shared-graph-process", "entry": "lead", "shared_tools": [search],
        "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "coordinate", "can_spawn": ["builder"], "tools": ["spawn", other, "report"]},
            "builder": {"role": "implement", "tools": ["report"]},
        },
    }, run_dir, known_tools={search, other})
    script = run_dir / "script.json"
    script.write_text(json.dumps([
        tool_chunks([(search, {"name": "graph_fixture"})]),
        tool_chunks([(search, {"name": "graph_fixture", "path": str(outside)})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Checked workspace symbols"})]),
    ]), encoding="utf-8")
    parent = FakeProvider([
        tool_chunks([("spawn", {"template": "builder", "task": "Check workspace symbols", "wait": True})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "Completed"})]),
    ])
    runtime = Runtime(definition, parent, run_dir, workspace=workspace,
                      process_workers=True, spawn_process=exec_mod.spawn)
    try:
        with patch.dict(os.environ, {"FORCHAT_CHILD_SCRIPT": str(script)}):
            root = runtime.start("Check the shared CodeGraph tool")
        worker = runtime.workers["n002-builder"]
        assert root.status == worker.status == "done", worker.report
        response, refusal = [row for row in runtime.log.query(type="tool_result", worker_id=worker.id) if row["tool"] == search]
        hit, = json.loads(response["result"])["hits"]
        assert hit["name"] == "graph_fixture_inside" and Path(hit["path"]) == source and hit["line"] == 1
        blocked, = runtime.log.query(type="tool_denied", worker_id=worker.id)
        assert blocked["tool"] == search and blocked["reason"]
        assert blocked["reason"] in refusal["result"]
    finally:
        runtime.log.close()


def _process_review_case(max_rounds=4):
    run_dir = tmpdir()
    workspace = RunWorkspace.at(run_dir / "workspace")
    (workspace.root / "candidate.txt").write_text("ready", encoding="utf-8")
    (workspace.root / "verify.py").write_text(
        "from pathlib import Path\nassert Path('candidate.txt').read_text() == 'ready'\n", encoding="utf-8",
    )
    tools = build()
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["candidate.txt"]}
    workflow = WorkflowDef.from_dict({
        "name": "review-in-process", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "can_spawn": ["reviewer"], "required_review": "reviewer",
                     "tools": ["spawn", "report"]},
            "reviewer": {"role": "review", "require_checks": True, "check_scope": scope,
                         "tools": ["read_state", "run_checks", "report"], "max_rounds": max_rounds},
        },
    }, run_dir, known_tools=set(tools))
    options = dict(workspace=workspace, process_workers=True, spawn_process=exec_mod.spawn,
                   external_tools=tools, guard=Policy(workspace.root).check)
    return run_dir, workflow, options


def _checked_reply(summary):
    return tool_chunks([("run_checks", {}), ("report", {
        "verdict": "PASS", "summary": summary, "include_check_receipt": True,
    })])


def test_single_worker_resume_keeps_process_execution_and_fresh_checks() -> None:
    run_dir, workflow, options = _process_review_case()
    script = run_dir / "script.json"
    root_model = FakeProvider([
        tool_chunks([("spawn", {"template": "reviewer", "task": "Check the current candidate", "wait": True})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "All checked"})]),
    ])
    script.write_text(json.dumps([_checked_reply("First process check")]), encoding="utf-8")
    with patch.dict(os.environ, {"FORCHAT_CHILD_SCRIPT": str(script)}):
        original = Runtime(workflow, root_model, run_dir, **options)
        try:
            assert original.start("Require independent review").status == "done"
            reviewer = original.workers["n002-reviewer"]
            assert published_check_receipt_view(reviewer)["delivery"] == 1
        finally:
            original.log.close()

        script.write_text(json.dumps([_checked_reply("Second process check")]), encoding="utf-8")
        coordinator = FakeProvider([])
        restored = Runtime(workflow, coordinator, run_dir, **options)
        try:
            reviewer = restored.resume_worker(reviewer.id)
            assert coordinator.calls == 0
            assert reviewer.status == "done" and reviewer.report.summary == "Second process check"
            assert published_check_receipt_view(reviewer)["delivery"] == reviewer.delivery == 2
        finally:
            restored.log.close()


def test_continuation_grants_the_review_worker_process_more_rounds() -> None:
    run_dir, workflow, options = _process_review_case(max_rounds=1)
    script = run_dir / "script.json"
    spawn = tool_chunks([("spawn", {"template": "reviewer", "task": "Check this candidate", "wait": True})])
    passed = tool_chunks([("report", {"verdict": "PASS", "summary": "All checked"})])
    partial = tool_chunks([("report", {"verdict": "FAIL", "summary": "Review did not finish"})])
    runtime = Runtime(workflow, FakeProvider([spawn, passed, spawn, passed, partial]), run_dir, **options)
    script.write_text(json.dumps([_checked_reply("Initial check")]), encoding="utf-8")
    try:
        with patch.dict(os.environ, {"FORCHAT_CHILD_SCRIPT": str(script)}):
            assert runtime.start("Require independent review").status == "done"
            script.write_text(json.dumps([
                tool_chunks([("read_state", {})]), tool_chunks([("read_state", {})]),
                _checked_reply("Check after round extension"),
            ]), encoding="utf-8")
            root = runtime.auto_resume("Recheck current delivery", round_limits={"reviewer": 3})

        assert root.status == "done" and root.report.verdict == "PASS"
        fresh = runtime.workers["n003-reviewer"]
        assert fresh.report.summary == "Check after round extension"
        assert published_check_receipt_view(fresh)
    finally:
        runtime.log.close()


def test_process_reviewer_uses_workflow_workspace_for_tool_policy() -> None:
    run_dir, workflow, options = _process_review_case()
    workflow.workers["reviewer"].check_scope = None  # This template allows unscoped check arguments.
    workspace = options["workspace"].root
    assigned = workspace / "assigned"
    assigned.mkdir()
    (assigned / "verify.py").write_bytes((workspace / "verify.py").read_bytes())
    allowed = {"checks": [{"script": str(assigned / "verify.py"), "cwd": str(workspace)}]}
    denied = {"checks": [{"script": str(workspace / "verify.py"), "cwd": str(workspace)}]}
    script = run_dir / "script.json"
    script.write_text(json.dumps([
        tool_chunks([("run_checks", denied)]),
        tool_chunks([("run_checks", allowed), ("report", {"verdict": "PASS", "summary": "Checked assigned files"})]),
    ]), encoding="utf-8")
    root_model = FakeProvider([
        tool_chunks([("spawn", {"template": "reviewer", "task": "Check the assigned folder", "wait": True,
                                "paths": ["assigned"]})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "All checked"})]),
        tool_chunks([("report", {"verdict": "FAIL", "summary": "Review blocked"})]),
    ])
    runtime = Runtime(workflow, root_model, run_dir, **options)
    try:
        with patch.dict(os.environ, {"FORCHAT_CHILD_SCRIPT": str(script)}):
            root = runtime.start("Require an independent review in its assigned folder")
        assert root.status == "done" and root.report.verdict == "PASS"
        rejected, = runtime.log.query(type="tool_denied", worker_id="n002-reviewer")
        assert "授权范围" in rejected["reason"]
        checked, = runtime.log.query(type="checks_result", worker_id="n002-reviewer")
        assert checked["passed"] is True
    finally:
        runtime.log.close()


def main() -> int:
    checks = [
        ("叶子 worker 子进程执行", test_leaf_worker_runs_in_subprocess),
        ("进程 Worker 在自己的工作区查询共享代码图谱", test_process_worker_uses_shared_code_graph_in_its_workspace),
        ("worker 子进程硬杀", test_process_worker_can_be_hard_killed),
        ("单 Worker 续跑保留子进程验收", test_single_worker_resume_keeps_process_execution_and_fresh_checks),
        ("续跑下发子进程复核轮数额度", test_continuation_grants_the_review_worker_process_more_rounds),
        ("子进程验收核对已分配工作区授权", test_process_reviewer_uses_workflow_workspace_for_tool_policy),
    ]
    return run("worker 进程化自检", checks)


if __name__ == "__main__":
    raise SystemExit(main())
