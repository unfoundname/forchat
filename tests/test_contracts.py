"""契约机器校验自检：hash 冻结、checks 执行、report 门禁、篡改检测。"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks

SPEC = {"type": "function", "function": {"name": "run_checks"}}


def test_consumer_can_read_full_selected_contract_after_handoff(tmp_path):
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"].update(tools=["write_contract", "spawn", "report"], can_spawn=["consumer"], hooks={})
    raw["workers"]["consumer"] = {"role": "check the error path", "tools": ["read_contracts", "report"]}
    definition = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)
    content = "请求字段约束。" * 1500 + "拒绝时返回 VERSION_CONFLICT，并保留用户草稿。"
    observed = []

    def consumer(messages):
        if not any(m["role"] == "tool" for m in messages):
            observed.append(messages[0]["content"])
            return tool_chunks([("contract", {"action": "read", "key": "save"})])
        observed.append(messages[-1]["content"])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "reviewed"})])

    root_script = TemplateResponder({
        "root": [tool_chunks([("write_contract", {"key": "save", "content": content, "status": "frozen"}),
                              ("write_contract", {"key": "other", "content": "unrelated contract"}),
                              ("spawn", {"template": "consumer", "task": "Verify save", "wait": True})]),
                 tool_chunks([("report", {"verdict": "PASS", "summary": "done"})])],
    })
    provider = FakeProvider(lambda messages: consumer(messages) if "模板 consumer，" in messages[0]["content"]
                            else root_script(messages))
    runtime = Runtime(definition, provider, tmp_path / "run")
    try:
        runtime.start("Verify the selected interface")
        assert runtime.state["contracts"]["save"]["sha256"] == hashlib.sha256(content.encode()).hexdigest()
        prompt, result = observed
        assert "contract 的 read" in prompt and "read_contracts" not in prompt and "VERSION_CONFLICT" not in prompt
        assert content in result and "unrelated contract" not in result
    finally:
        runtime.log.close()


def _workflow() -> WorkflowDef:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = [
        "write_contract", "verify_contract", "report",
    ]
    raw["workers"]["root"]["can_spawn"] = []
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["root"]["require_contracts"] = True
    return WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)


def _contract_call(content: str, checks: bool = True) -> dict:
    args = {
        "key": "GET /api/videos",
        "content": content,
        "checks": [{"name": "shape", "script": "shape.py"}],
    }
    return {"key": args["key"], "content": content, "checks": args["checks"]}


def test_contract_hash_and_checks_pass() -> None:
    workflow = _workflow()
    content = '{"items": "Video[]"}'
    passed = "验收总结果：PASS\n- shape: PASS"
    provider = FakeProvider(
        TemplateResponder(
            {
                "root": [
                    tool_chunks([("write_contract", _contract_call(content))]),
                    tool_chunks([("verify_contract", {})]),
                    tool_chunks([("report", {"verdict": "PASS", "summary": "完成"})]),
                ]
            }
        )
    )
    runtime = Runtime(
        workflow, provider, tmpdir(),
        external_tools={"run_checks": (SPEC, lambda _args: passed)},
    )
    root = runtime.start("任务")

    stored = runtime.state["contracts"]["GET /api/videos"]
    assert stored["sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert stored["checks"]
    assert runtime.log.query(type="contract_verified")
    assert root.status == "done"
    assert root.report.summary == "完成"


def test_contract_failed_checks_reject_report() -> None:
    workflow = _workflow()
    failed = "验收总结果：FAIL\n- shape: FAIL"
    provider = FakeProvider(
        TemplateResponder(
            {
                "root": [
                    tool_chunks([("write_contract", _contract_call("x"))]),
                    tool_chunks([("report", {"verdict": "PASS", "summary": "偷跑"})]),
                    tool_chunks([("report", {"verdict": "PASS", "summary": "再偷跑"})]),
                ]
            }
        )
    )
    runtime = Runtime(
        workflow, provider, tmpdir(),
        external_tools={"run_checks": (SPEC, lambda _args: failed)},
    )
    root = runtime.start("任务")

    rejected = runtime.log.query(type="report_rejected")
    assert rejected and rejected[0]["reason"] == "contract", rejected
    assert runtime.log.query(type="contract_violation")[0]["reason"] == "checks"
    assert root.status == "failed"
    assert runtime.contract_violation_count >= 1


def test_contract_tamper_detected() -> None:
    workflow = _workflow()
    provider = FakeProvider(
        TemplateResponder(
            {
                "root": [
                    tool_chunks([("report", {"verdict": "PASS", "summary": "直接交"})]),
                    tool_chunks([("report", {"verdict": "PASS", "summary": "再交"})]),
                ]
            }
        )
    )
    runtime = Runtime(
        workflow, provider, tmpdir(),
        external_tools={"run_checks": (SPEC, lambda _args: "验收总结果：PASS")},
    )
    runtime.state["contracts"] = {
        "api": {
            "content": "被改过的契约",
            "version": 1,
            "sha256": hashlib.sha256("原始契约".encode("utf-8")).hexdigest(),
            "checks": [{"name": "shape", "script": "shape.py"}],
        }
    }
    root = runtime.start("任务")

    violations = runtime.log.query(type="contract_violation")
    assert violations and violations[0]["reason"] == "hash", violations
    assert root.status == "failed"


def _runtime_with_workers():
    from forchat.primitives.types import WorkerInstance

    workflow = _workflow()
    runtime = Runtime(
        workflow, FakeProvider([]), tmpdir(),
        external_tools={"run_checks": (SPEC, lambda _args: "验收总结果：PASS")},
    )
    root = WorkerInstance(id="root-1", template="root", task="t", status="running")
    coder = WorkerInstance(id="n002-coder", template="root", task="t",
                           parent_id="root-1", status="running")
    runtime.workers = {root.id: root, coder.id: coder}
    return runtime, root, coder, workflow


def test_contract_change_protocol() -> None:
    runtime, root, coder, workflow = _runtime_with_workers()
    tpl = workflow.workers["root"]
    runtime._tool_write_contract(root, tpl, {
        "key": "api", "content": "v1", "status": "draft",
        "checks": [{"name": "c", "script": "c.py"}],
    })
    assert runtime.state["contracts"]["api"]["status"] == "draft"

    out = runtime._tool_propose_contract_change(coder, tpl, {
        "key": "api", "reason": "缺少分页字段", "content": "v2 with page",
        "affected": ["feat/list"], "status": "frozen",
        "checks": [{"name": "c", "script": "c.py"}],
    })
    assert "已提交" in out, out
    change_id = next(iter(runtime.state["contract_changes"]))

    denied = runtime._tool_decide_contract_change(coder, tpl,
                                                  {"change_id": change_id, "approve": True})
    assert "只有 root" in denied, denied

    approved = runtime._tool_decide_contract_change(root, tpl, {
        "change_id": change_id, "approve": True, "note": "接受",
    })
    assert "已批准" in approved, approved
    current = runtime.state["contracts"]["api"]
    assert current["version"] == 2 and current["status"] == "frozen"
    assert runtime.log.query(type="contract_change_decided")[0]["approved"] is True


def test_report_contract_version_mismatch() -> None:
    runtime, root, _coder, workflow = _runtime_with_workers()
    tpl = workflow.workers["root"]
    tpl.require_contracts = False
    runtime._tool_write_contract(root, tpl, {
        "key": "api", "content": "v1", "status": "frozen",
    })
    ok = runtime._tool_report(root, tpl, {
        "verdict": "PASS",
        "summary": "v1 完成", "contracts_used": {"api": 1},
    })
    assert ok == "report 已记录", ok

    runtime._tool_write_contract(root, tpl, {
        "key": "api", "content": "v2", "status": "frozen", "replace": True,
    })
    rejected = runtime._tool_report(root, tpl, {
        "verdict": "PASS",
        "summary": "旧版本", "contracts_used": {"api": 1},
    })
    assert "已升到 v2" in rejected, rejected
    assert runtime.log.query(type="contract_version_mismatch")


def test_contract_coverage_gate() -> None:
    runtime, root, _coder, workflow = _runtime_with_workers()
    tpl = workflow.workers["root"]
    runtime._tool_write_contract(root, tpl, {
        "key": "api", "content": "x", "status": "frozen",
        "covers": ["GET /api/videos", "src/pages/*.tsx"],
    })
    surface = tmpdir() / "surface.json"
    surface.write_text(json.dumps({
        "items": ["GET /api/videos", "src/pages/home.tsx"],
        "exceptions": [],
    }), encoding="utf-8")
    assert runtime._check_coverage(str(surface)) is None

    surface.write_text(json.dumps({
        "items": ["GET /api/videos", "GET /api/legacy"],
        "exceptions": [],
    }), encoding="utf-8")
    problem = runtime._check_coverage(str(surface))
    assert problem and "GET /api/legacy" in problem, problem

    surface.write_text(json.dumps({
        "items": ["GET /api/videos", "GET /api/legacy"],
        "exceptions": ["GET /api/legacy"],
    }), encoding="utf-8")
    assert runtime._check_coverage(str(surface)) is None
    assert runtime.log.query(type="contract_coverage_checked")


def test_coverage_rejects_empty_or_malformed_manifest() -> None:
    runtime, root, _, workflow = _runtime_with_workers()
    tpl = workflow.workers["root"]
    runtime._tool_write_contract(root, tpl, {"key": "api", "content": "v1", "covers": ["*"]})
    surface = tmpdir() / "surface.json"
    for data in ([], {"items": [{"name": "missing id"}]}, {"items": ["ok", {}]},
                 {"items": [23]}, {"items": ["  "]}, {"items": ["ok"], "exceptions": "ok"}):
        surface.write_text(json.dumps(data), encoding="utf-8")
        assert runtime._check_coverage(str(surface)), data


def test_explicit_contract_verification_distinguishes_hash_only() -> None:
    runtime, root, _, workflow = _runtime_with_workers()
    tpl = workflow.workers["root"]
    tpl.require_contracts = False
    runtime._tool_write_contract(root, tpl, {"key": "api", "content": "v1"})
    result = runtime._tool_verify_contract(root, tpl, {"key": "api"})
    assert "仅核对内容哈希" in result and "api" in result and "PASS" not in result


def main() -> int:
    checks = [
        ("契约 hash + checks 通过", test_contract_hash_and_checks_pass),
        ("checks 失败拒绝 report", test_contract_failed_checks_reject_report),
        ("契约篡改被检测", test_contract_tamper_detected),
        ("契约变更协议", test_contract_change_protocol),
        ("report 契约版本门禁", test_report_contract_version_mismatch),
        ("契约覆盖矩阵", test_contract_coverage_gate),
    ]
    return run("契约机器校验自检", checks)


if __name__ == "__main__":
    raise SystemExit(main())
