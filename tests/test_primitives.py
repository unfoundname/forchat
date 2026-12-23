"""原语层自检：运行时、配置、围栏、事件流、续跑、预算。

    python tests/test_primitives.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, assert_invalid_workflow, replay_runtime, run, tmpdir

from forchat.primitives import Replay, Runtime, WorkflowDef
from forchat.primitives.store import EventLog
from forchat.primitives.types import Budget
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def test_command_after_dispatch_requires_an_accepted_child(tmp_path):
    from _dispatch_checks import check_command_after_dispatch
    check_command_after_dispatch(tmp_path)


def test_workflow_action_requires_an_active_worker():
    """A scheduled probe cannot bypass a Worker's tool grants or run without its owner."""
    from forchat.primitives.runtime_tool_pipeline import workflow_action

    assert workflow_action(object(), "run_checks", {}, trigger="merge") == (None, "")


def test_worker_can_fold_a_consumed_range_before_the_host_limit(tmp_path):
    from test_worker_compress import exercise_selective_compression
    exercise_selective_compression(tmp_path)


def test_budget() -> None:
    budget = Budget(tokens=10, wall_seconds=5)
    budget.charge(tokens=9)
    assert not budget.exhausted()
    budget.charge(tokens=2)
    assert budget.exhausted()
    assert budget.snapshot()["tokens"] == [11, 10]
    unlimited = Budget(spent_tokens=10**12)
    assert not unlimited.exhausted() and unlimited.tokens == 0
    assert Budget().wall_seconds == 14400.0


def test_eventlog() -> None:
    log = EventLog(tmpdir())
    log.append("worker_started", worker_id="n001", template="root")
    log.append("tool_call", worker_id="n001", tool="spawn", arguments={"template": "coder"})
    log.append("tool_call", worker_id="n002", tool="report")

    assert len(log.read()) == 3
    assert len(log.query(type="tool_call")) == 2
    assert len(log.query(type="tool_call", worker_id="n002")) == 1
    path = log.artifact("note.txt", "hello")
    assert (log.root / path).read_text(encoding="utf-8") == "hello"


def test_workflow_rejects_unknown_tool() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["spawn", "teleport"]
    assert_invalid_workflow(raw, "teleport")


def test_workflow_rejects_bad_spawn_target() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["can_spawn"] = ["ghost"]
    assert_invalid_workflow(raw, "ghost")


def test_workflow_rejects_missing_role_file() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["role_file"] = "prompts/nope.md"
    assert_invalid_workflow(raw, "role_file")


def test_delegated_scope_requires_a_passing_child():
    from test_delegated_pass import exercise_delegated_pass

    exercise_delegated_pass(tmpdir())


def test_workflow_rejects_unknown_top_key() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["unknown_section"] = {}
    assert_invalid_workflow(raw, "unknown_section")


def test_workflow_rejects_bad_max_rounds() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["max_rounds"] = 0
    assert_invalid_workflow(raw, "max_rounds")


def test_explicit_merge_collects_signed_commits_once() -> None:
    from test_slice_merge import exercise_explicit_merge
    exercise_explicit_merge(tmpdir())


def test_query_program_filters_intermediate_data_in_one_turn():
    from test_program_tools import exercise_query_program
    exercise_query_program(tmpdir())


def test_replay_review_and_tree() -> None:
    def capture_before_finish(runtime):
        assert not runtime.log.query(type="run_finished")
        return "e" * 64
    runtime = replay_runtime(capture_before_finish)
    assert runtime.log.query(type="run_finished")[0]["candidate_sha256"] == "e" * 64
    replay = Replay(runtime.log)
    text = replay.review()
    assert "report" in text and "n001-root" in text
    assert replay.tree().startswith("n001-root")


def test_replay_summary() -> None:
    runtime = replay_runtime()
    summary = Replay(runtime.log).summary()
    assert "n001-root" in summary
    assert "root" in summary and "done" in summary


def test_skill_mounted_into_prompt() -> None:
    """技能是配置挂载：正文由装配层注入，原语层只拿到 name -> body。"""
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["skills"] = ["demo"]
    raw["workers"]["root"]["can_spawn"] = []
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["root"]["tools"] = ["report"]
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent, known_skills={"demo"})

    provider = FakeProvider(
        TemplateResponder({"root": [tool_chunks([("report", {"verdict": "PASS", "summary": "ok"})])]})
    )
    runtime = Runtime(workflow, provider, tmpdir(), skill_loader=lambda name: f"BODY-{name}")
    runtime.start("任务")

    system = provider.seen[0][0]["content"]
    assert "已挂载技能" in system and "BODY-demo" in system, system


def test_wall_clock_fence() -> None:
    """整轮运行的墙钟上限：超时后不再接受新的派生。"""
    workflow = WorkflowDef.load(MINIMAL)
    runtime = Runtime(
        workflow,
        FakeProvider(TemplateResponder({"root": [tool_chunks([("report", {"verdict": "PASS", "summary": "x"})])]})),
        tmpdir(),
    )
    runtime.run_deadline = time.time() - 1
    assert runtime._create_worker("coder", "太晚了", None, 1) is None
    rejected = runtime.log.query(type="spawn_rejected")
    assert rejected and rejected[0]["reason"] == "wall_clock"
    runtime.scheduler.shutdown()



def test_eventlog_cross_process_append() -> None:
    """两个进程同时写同一个 run 目录：文件锁保证不互相插行。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    work = tmpdir()
    script = work / "writer.py"
    script.write_text(
        "import sys\n"
        "from forchat.primitives.store import EventLog\n"
        "log = EventLog(sys.argv[1])\n"
        "for index in range(40):\n"
        "    log.append('noise', writer=sys.argv[2], index=index)\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    run_dir = work / "run"
    procs = [
        subprocess.Popen([sys.executable, str(script), str(run_dir), name], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for name in ("a", "b")
    ]
    for proc in procs:
        proc.wait(timeout=60)
        assert proc.returncode == 0, proc.stderr.read() if proc.stderr else b""

    events = EventLog(run_dir).read()
    assert len(events) == 80, len(events)
    assert {event.get("writer") for event in events} == {"a", "b"}


def test_tool_events_split_from_main_log() -> None:
    """工具全文进 tools.jsonl；events.jsonl 只留截断摘要（不灌大文本）。"""
    from forchat.primitives.store import EventLog

    run_dir = tmpdir()
    log = EventLog(run_dir)
    big = "x" * 2000
    log.append("tool_result", worker_id="w1", tool="read", result=big)

    events = [json.loads(line) for line in
              (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    tools = [json.loads(line) for line in
             (run_dir / "tools.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(events) == 1 and len(tools) == 1
    assert len(events[0]["result"]) == 500
    assert len(tools[0]["result"]) == 2000
    assert tools[0]["worker_id"] == "w1"


def test_tools_log_rotates() -> None:
    """tools.jsonl 超过阈值也要滚动，不能无限涨。"""
    import os

    from forchat.primitives.store import EventLog

    old = os.environ.get("FORCHAT_EVENT_LOG_MB")
    os.environ["FORCHAT_EVENT_LOG_MB"] = "0.004"
    try:
        run_dir = tmpdir()
        log = EventLog(run_dir)
        for _ in range(40):
            log.append("tool_result", worker_id="w", tool="t", result="x" * 300)
    finally:
        if old is None:
            os.environ.pop("FORCHAT_EVENT_LOG_MB", None)
        else:
            os.environ["FORCHAT_EVENT_LOG_MB"] = old

    assert list(run_dir.glob("tools.*.jsonl")), list(run_dir.iterdir())
    assert (run_dir / "tools.jsonl").is_file()


def test_completed_worker_reuse_needs_followup() -> None:
    """Without follow-up, a completed owner cannot repair with its retained context."""
    from test_worker_followup import _run_followup

    runtime = _run_followup(True)
    assert len(runtime.workers) == 2
    assert runtime.workers["n002-child"].delivery == 2


def test_task_must_be_nonempty_text_before_provider_call() -> None:
    workflow = WorkflowDef.load(MINIMAL)
    for invalid in (None, {}, 1, "", " \n\t"):
        provider = FakeProvider([])
        runtime = Runtime(workflow, provider, tmpdir())
        try:
            try:
                runtime.start(invalid)
            except ValueError as exc:
                assert "task" in str(exc)
            else:
                raise AssertionError("invalid task must fail before creating a worker")
            assert runtime._create_worker("coder", invalid, None, 0) is None
            assert runtime.log.query(type="spawn_rejected")[-1]["reason"] == "invalid_task"
            assert not provider.calls and not runtime.workers
        finally:
            runtime.scheduler.shutdown()
            runtime.log.close()


def test_worker_self_status_is_distinct_from_id_and_report() -> None:
    from forchat.primitives import Replay

    provider = FakeProvider([tool_chunks([
        ("update_worker_status", {"name": "修复导航色", "action": "比对默认与悬停颜色"}),
        ("report", {"verdict": "PASS", "summary": "证据已另行提交"}),
    ])])
    runtime = Runtime(WorkflowDef.load(MINIMAL), provider, tmpdir())
    worker = runtime.start("修复导航")
    node = Replay(runtime.log).graph()["nodes"][0]
    assert node["id"] == worker.id and node["template"] == "root"
    assert node["name"] == "修复导航色" and node["action"] == "比对默认与悬停颜色"
    assert node["summary"] == "证据已另行提交" and provider.calls == 1
    runtime.log.append("worker_resumed", worker_id=worker.id, delivery=2, new_delivery=True)
    assert Replay(runtime.log).graph()["nodes"][0]["name"] is None


def test_spawn_batch_only_blocks_children_with_missing_inputs() -> None:
    from forchat.primitives import RunWorkspace

    base = tmpdir()
    workspace = RunWorkspace.at(base / "workspace")
    (workspace.root / "ready.txt").write_text("ready", encoding="utf-8")
    workflow = WorkflowDef.from_dict({
        "name": "fixed-inputs", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "report"], "can_spawn": ["leaf"]},
            "leaf": {"role": "work", "tools": ["report"]},
        },
    }, base_dir=base)
    provider = FakeProvider(TemplateResponder({
        "root": [
            tool_chunks([("spawn_batch", {"wait": True, "children": [
                {"template": "leaf", "task": "blocked slice", "required_inputs": ["missing.txt"]},
                {"template": "leaf", "task": "ready slice", "required_inputs": ["ready.txt"]},
            ]})]),
            tool_chunks([("report", {"verdict": "FAIL", "summary": "ready slice delivered"})]),
        ],
        "leaf": [tool_chunks([("report", {"verdict": "PASS", "summary": "ready file handled"})]) for _ in range(2)],
    }))
    runtime = Runtime(workflow, provider, base / "run", workspace=workspace)
    runtime.start("one missing input must not hold a batch")
    leaves = [worker for worker in runtime.workers.values() if worker.template == "leaf"]
    assert [(w.task, w.status) for w in leaves] == [("ready slice", "done")]
    rejected = runtime.log.query(type="spawn_rejected")
    assert rejected[0]["reason"] == "input_unavailable" and rejected[0]["path"] == "missing.txt"
    assert provider.calls == 3


def _contract_report_case(correct: bool | None, *, registered: bool = True):
    from forchat.primitives import RunWorkspace
    from forchat.tool_bridge import build

    base = tmpdir()
    workspace = RunWorkspace.at(base / "workspace")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "fixed-component-report", "entry": "component", "limits": {"shared_workspace": True},
        "workers": {"component": {"role": "deliver", "max_rounds": 1,
                                  "tools": ["write_contract", "write_file", "report"]}},
    }, base_dir=base, known_tools=set(tools))
    delivery = {"verdict": "PASS", "summary": "component implementation finished",
                "evidence": ["checked the component"], "contracts_used": {"api": 1}}
    corrected = {**delivery, "contracts_used": {"api.search": 1}} if correct else delivery
    if correct is None:
        corrected = {key: value for key, value in delivery.items() if key != "contracts_used"}
    provider = FakeProvider([
        tool_chunks([
            *([("write_contract", {"key": "api.search", "content": "frozen", "status": "frozen"})] if registered else []),
            ("write_file", {"path": "component.ts", "content": "export const result = 42;\n"}),
        ]),
        tool_chunks([("report", delivery)]),
        tool_chunks([
            ("write_file", {"path": "unexpected.ts", "content": "out of report-only scope"}),
            ("report", corrected),
        ]),
    ])
    runtime = Runtime(workflow, provider, base / "run", workspace=workspace, external_tools=tools)
    worker = runtime.start("deliver the component")
    assert (workspace.root / "component.ts").is_file()
    assert not (workspace.root / "unexpected.ts").exists()
    return runtime, worker


def test_invalid_contract_report_preserves_component_delivery() -> None:
    for correction in (False, None):
        runtime, worker = _contract_report_case(correction)
        assert worker.status == "failed" and worker.report.verdict == "FAIL"
        assert worker.report.summary == "component implementation finished"
        assert "component.ts" in worker.report.artifacts
        assert worker.report.contracts_used == {}
        assert runtime.log.query(type="worker_delivery_preserved")[0]["delivery"] == 1


def test_contract_report_gets_one_report_only_correction_after_round_limit() -> None:
    runtime, worker = _contract_report_case(True)
    assert worker.status == "done" and worker.report.contracts_used == {"api.search": 1}
    assert len(runtime.log.query(type="round_start")) == 3
    assert not runtime.log.query(type="worker_delivery_preserved")


def test_empty_contract_registry_allows_report_correction() -> None:
    runtime, worker = _contract_report_case(None, registered=False)
    assert worker.status == "done" and worker.report.contracts_used == {}
    assert len(runtime.log.query(type="report_rejected")) == 1


def test_spawn_blocks_unwritable_declared_output() -> None:
    from test_output_preflight import check_batch_output_scope

    check_batch_output_scope(tmpdir())


def _repair_case(changes: tuple[int, int], *, measured: bool = False):
    from forchat.primitives import RunWorkspace
    from forchat.tool_bridge import build

    base = tmpdir()
    workspace = RunWorkspace.at(base / "workspace")
    (workspace.root / "candidate.txt").write_text("2", encoding="utf-8")
    metric = "FORCHAT_DISTANCE" if measured else "gap"
    (workspace.root / "check.py").write_text(
        "from pathlib import Path\n"
        "gap = int(Path('candidate.txt').read_text().split()[0])\n"
        f"print(f'{metric}={{gap}}')\nraise SystemExit(gap != 0)\n", encoding="utf-8",
    )
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "fixed-repair", "entry": "repair", "limits": {"shared_workspace": True},
        "workers": {"repair": {"role": "repair one gap", "repair_stall_limit": 2,
                               "tools": ["run_checks", "write_file", "report"]}},
    }, base_dir=base, known_tools=set(tools))
    check = ("run_checks", {"checks": [{"name": "layout gap", "script": "check.py"}]})
    provider = FakeProvider([
        tool_chunks([check]),
        tool_chunks([("write_file", {"path": "candidate.txt", "content": f"{changes[0]} first"}), check]),
        tool_chunks([("write_file", {"path": "candidate.txt", "content": f"{changes[1]} second"}), check,
                     ("write_file", {"path": "after-check.txt", "content": "next action"})]),
        tool_chunks([("report", {"verdict": "PASS", "summary": "finished repair"})]),
    ])
    runtime = Runtime(workflow, provider, base / "run", workspace=workspace, external_tools=tools)
    worker = runtime.start("make the gap zero")
    return runtime, worker, provider


def test_repair_stops_after_two_unchanged_rechecks() -> None:
    runtime, worker, provider = _repair_case((2, 2))
    assert provider.calls == 3
    assert worker.status == "failed" and worker.report.verdict == "FAIL"
    assert "layout gap" in worker.report.summary
    assert runtime.log.query(type="repair_stalled")[0]["unchanged"] == 2
    assert not (Path(worker.workspace_path) / "after-check.txt").is_file()


def test_repair_continues_when_same_check_measures_progress() -> None:
    for measured in (False, True):
        runtime, worker, provider = _repair_case((1, 0), measured=measured)
        assert provider.calls == 4 and worker.status == "done"
        assert not runtime.log.query(type="repair_stalled")


def test_measured_repair_stops_on_consecutive_regressions() -> None:
    runtime, worker, provider = _repair_case((3, 4), measured=True)
    assert provider.calls == 3 and worker.report.verdict == "FAIL"
    event = runtime.log.query(type="repair_stalled")[0]
    assert event["best_distances"] == [2.0] and event["distances"] == [4.0]


def test_ready_worker_is_accepted_before_slow_service() -> None:
    from _dispatch_checks import check_ready_worker
    check_ready_worker()


def test_requirement_scope_and_image_evidence() -> None:
    from test_requirement_driven import exercise_requirement_gate
    exercise_requirement_gate(tmpdir())


def test_acceptance_precedes_implementation() -> None:
    from test_requirement_plan import exercise_first_dispatch
    exercise_first_dispatch(tmpdir())


def test_checkpoint_wakes_dispatcher_before_signoff() -> None:
    from test_requirement_checkpoints import exercise_checkpoint_wakeup
    exercise_checkpoint_wakeup(tmpdir())


def main() -> int:
    checks = [
        ("budget 记账与判废", test_budget),
        ("单轮组合查询只返回选中内容", test_query_program_filters_intermediate_data_in_one_turn),
        ("只合并本轮直属子项的已签收提交", test_explicit_merge_collects_signed_commits_once),
        ("子需求沿用验收项并回读当前截图", test_requirement_scope_and_image_evidence),
        ("主需求验收先于实现固定", test_acceptance_precedes_implementation),
        ("中间提交唤醒派工，不提前签收", test_checkpoint_wakes_dispatcher_before_signoff),
        ("首派前保留规划工具并延后命令", lambda: test_command_after_dispatch_requires_an_accepted_child(tmpdir())),
        ("工作流触发动作须有当前执行者", test_workflow_action_requires_an_active_worker),
        ("父交付依赖本轮直接复核", test_parent_needs_current_review),
        ("委派的审查须分别通过", test_delegated_scope_requires_a_passing_child),
        ("同一 worker 完成后续派", test_completed_worker_reuse_needs_followup),
        ("worker 自命名与动作事件", test_worker_self_status_is_distinct_from_id_and_report),
        ("任务先校验再调用模型", test_task_must_be_nonempty_text_before_provider_call),
        ("批量派发独立核对输入", test_spawn_batch_only_blocks_children_with_missing_inputs),
        ("就绪分支先于慢服务独立验收", test_ready_worker_is_accepted_before_slow_service),
        ("契约引用错误仍保留交付", test_invalid_contract_report_preserves_component_delivery),
        ("报告引用可限次纠正", test_contract_report_gets_one_report_only_correction_after_round_limit),
        ("同基准重复失败时暂停返修", test_repair_stops_after_two_unchanged_rechecks),
        ("同基准差异缩小时继续返修", test_repair_continues_when_same_check_measures_progress),
        ("事件流跨进程追加", test_eventlog_cross_process_append),
        ("工具事件分离存储", test_tool_events_split_from_main_log),
        ("工具日志滚动", test_tools_log_rotates),
        ("eventlog 追加/查询/附件", test_eventlog),
        ("workflow 拒绝未知工具", test_workflow_rejects_unknown_tool),
        ("workflow 拒绝不存在的派生目标", test_workflow_rejects_bad_spawn_target),
        ("workflow 拒绝缺失 role_file", test_workflow_rejects_missing_role_file),
        ("workflow 拒绝未知顶层字段", test_workflow_rejects_unknown_top_key),
        ("workflow 拒绝 max_rounds=0", test_workflow_rejects_bad_max_rounds),
        ("replay：review 与 tree", test_replay_review_and_tree),
        ("replay summary", test_replay_summary),
        ("技能挂载进系统提示", test_skill_mounted_into_prompt),
        ("围栏：整轮墙钟", test_wall_clock_fence),
    ]
    return run("原语自检", checks)


def test_parent_needs_current_review():
    from test_required_review import exercise_required_review
    exercise_required_review(tmpdir())

if __name__ == "__main__":
    raise SystemExit(main())
