from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

from forchat.command_result import record_environment_blocker
from forchat.heavy_environment import attach_environment_routing
from forchat.primitives import EventLog
from forchat.workflows.runtime_tool_effects import (
    observe_tool_execution,
    record_observed_tool_effects,
)


def _runtime(tmp_path):
    def worker(identifier, template):
        return SimpleNamespace(id=identifier, template=template, status="running", report=None,
                               delivery=1, parent_id=None)

    root = worker("n001-root", "root")
    delivery = worker("n002-delivery_lead", "delivery_lead")
    owner = worker("n003-environment", "environment")
    page = worker("n004-ui_page_lead", "ui_page_lead")
    runtime = SimpleNamespace(wf=SimpleNamespace(workers={"environment": None}),
                              workspace=SimpleNamespace(root=tmp_path.resolve()),
                              workers={item.id: item for item in (root, delivery, owner, page)},
                              log=EventLog(tmp_path / "run"), _lock=RLock(), _queue_input=Mock())
    return runtime, delivery, owner, page


def test_one_note_per_frozen_environment_input_survives_routing_recovery(tmp_path):
    runtime, delivery, owner, page = _runtime(tmp_path)
    try:
        attach_environment_routing(runtime)
        notify = runtime.on_environment_blocker
        first = {"tool": "pnpm", "reason": "managed_dependencies_invalid",
                 "cwd": str(tmp_path / "page-one"), "inputs_sha256": "a" * 64}
        second = {**first, "cwd": str(tmp_path / "page-two")}
        event = {"tool_call_id": "first"}
        assert owner.id in notify(page, first, event, "锁文件/清单未就绪")
        assert runtime._queue_input.call_args.args[0] is owner
        assert "page-one" in runtime._queue_input.call_args.args[1]

        attach_environment_routing(runtime)
        notify = runtime.on_environment_blocker
        assert "已告知" in notify(page, second, {"tool_call_id": "repeat"}, "锁文件/清单未就绪")
        assert runtime._queue_input.call_count == 1
        assert owner.id in notify(page, {**second, "inputs_sha256": "b" * 64}, event, "新版输入有缺口")
        assert runtime._queue_input.call_count == 2
        owner.status = "done"
        assert delivery.id in notify(page, first, event, "尚不可执行")
        assert runtime._queue_input.call_args.args[0] is delivery
        assert f"原环境负责人 {owner.id}" in runtime._queue_input.call_args.args[1]
        assert len(runtime.log.query(type="environment_blocker_routed")) == 3
    finally:
        runtime.log.close()


def test_host_blocker_routes_to_owner_without_losing_valid_evidence(tmp_path):
    runtime, _, owner, page = _runtime(tmp_path)
    try:
        attach_environment_routing(runtime)
        original_receipt = {"independent": "current"}
        page.check_receipt = original_receipt
        event = {"tool": "bash", "tool_call_id": "missing-node", "ts": 0}
        with observe_tool_execution(runtime, page, "bash", event, {}, None, False) as execution:
            hint = record_environment_blocker("node", tmp_path, "executable_missing")
        result = record_observed_tool_effects(runtime, page, "bash", "找不到 node" + hint, {},
                                              event, execution)
        assert owner.id in result
        assert page.check_receipt is original_receipt
        assert runtime._queue_input.call_args.args[0] is owner
        blocked, = runtime.log.query(type="command_environment_blocked")
        assert blocked["tool_call_id"] == "missing-node"
        assert blocked["missing_tool"] == "node"
    finally:
        runtime.log.close()
