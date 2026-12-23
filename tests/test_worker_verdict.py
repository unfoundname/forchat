"""report verdict semantics: FAIL must not be marked done."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def _run_with_verdict(verdict: str):
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["root"]["tools"] = ["report"]
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)

    responder = TemplateResponder(
        {"root": [tool_chunks([("report", {"summary": "测试交付", "verdict": verdict})])]}
    )
    runtime = Runtime(workflow, FakeProvider(responder), tmpdir())
    return runtime.start("任务")


def test_legacy_verdict_is_readable_but_cannot_be_submitted() -> None:
    from forchat.primitives.types import Report

    original = {"status": "failed", "verdict": "PARTIAL", "summary": "old"}
    assert Report.from_dict(original, "n-old").verdict == "PARTIAL"
    _reject_then_correct({"verdict": "PARTIAL", "summary": "new"})


def test_fail_report_is_not_done() -> None:
    root = _run_with_verdict("FAIL")
    assert root.status == "failed"
    assert root.report is not None
    assert root.report.verdict == "FAIL"


def test_pass_report_is_done() -> None:
    root = _run_with_verdict("PASS")
    assert root.status == "done"
    assert root.report is not None
    assert root.report.verdict == "PASS"


def _reject_then_correct(payload) -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"].update(tools=["report"], hooks={}, max_rounds=3)
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)
    provider = FakeProvider([
        tool_chunks([("report", payload)]),
        tool_chunks([("report", {"summary": "已纠正报告", "verdict": "FAIL"})]),
    ])
    runtime = Runtime(workflow, provider, tmpdir())
    root = runtime.start("交付后如实报告")
    assert provider.calls == 2, "无效报告不得结束worker或默认成为PASS"
    assert root.report.summary == "已纠正报告"
    assert root.report.verdict == "FAIL"
    assert any(e["type"] == "report_rejected" for e in runtime.log.read())


def test_nested_arguments_report_is_rejected() -> None:
    # Minimized n021 sample: the real report was wrongly wrapped in arguments.
    _reject_then_correct({"arguments": {
        "summary": "源码已自测，8010旧进程尚未重启", "verdict": "PASS",
        "unresolved": ["实际服务版本尚未匹配"],
    }})


def test_report_rejects_missing_and_mistyped_fields() -> None:
    valid = {"summary": "交付", "verdict": "PASS"}
    invalid = [
        {}, {"summary": "交付"}, {"verdict": "PASS"}, [], "交付", None,
        {**valid, "summary": "  \n"}, {**valid, "summary": 1},
        {**valid, "verdict": "pass"}, {**valid, "verdict": "DONE"},
        {**valid, "verdict": None}, {**valid, "verdict": []}, {**valid, "verdict": True},
        {**valid, "status": "done"},
        {**valid, "contracts_used": []}, {**valid, "contracts_used": {"api": True}},
        {**valid, "contracts_used": {"api": "1"}}, {**valid, "contracts_used": {"api": 0}},
        {**valid, "contracts_used": {"": 1}}, {**valid, "contracts_used": {"api": 1.5}},
    ]
    for field in ("artifacts", "decisions", "unresolved", "evidence"):
        invalid.extend([{**valid, field: item} for item in ("path", [1], [None], [" "])])
    for payload in invalid:
        _reject_then_correct(payload)


def test_pass_can_preserve_external_limits_without_claiming_independent_acceptance() -> None:
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"].update(tools=["report"], hooks={})
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)
    payload = {"summary": "本地实现已交付", "verdict": "PASS",
               "unresolved": ["外部部署不在本次范围"], "evidence": ["本地自查记录"]}
    runtime = Runtime(workflow, FakeProvider([tool_chunks([("report", payload)])]), tmpdir())
    root = runtime.start("只交付本地实现")
    assert root.status == "done"
    assert root.report.unresolved == payload["unresolved"]
    assert root.report.evidence == payload["evidence"]
    assert root.checks_passed is not True


def test_report_schema_requires_explicit_verdict() -> None:
    from forchat.workflows.report_input import REPORT_FIELDS
    from forchat.workflows.runtime_specs import TOOL_SPECS

    schema = TOOL_SPECS["report"]["function"]["parameters"]
    assert set(schema["required"]) == {"summary", "verdict"}
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == REPORT_FIELDS - {"case_results", "delivery_commands", "integration_required"}


def test_live_report_schema_stays_stable_and_host_rejects_unknown_or_stale_contracts(tmp_path):
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"].update(tools=["write_contract", "report"], hooks={})
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)
    seen = []

    class CaptureProvider(FakeProvider):
        def stream(self, model, messages, tools=None):
            report = next(spec for spec in tools if spec["function"]["name"] == "report")
            seen.append(json.dumps(report, ensure_ascii=False))
            return super().stream(model, messages, tools)

    provider = CaptureProvider([
        tool_chunks([("report", {"summary": "Unregistered", "verdict": "PASS", "contracts_used": {"service": 1}})]),
        tool_chunks([("write_contract", {"key": "service", "content": "Version 1"})]),
        tool_chunks([("write_contract", {"key": "service", "content": "Version 2", "replace": True})]),
        tool_chunks([("report", {"summary": "Stale", "verdict": "PASS", "contracts_used": {"service": 1}})]),
        tool_chunks([("report", {"summary": "Delivered", "verdict": "PASS", "contracts_used": {"service": 2}})]),
    ])
    runtime = Runtime(workflow, provider, tmp_path / "run")
    try:
        root = runtime.start("Register a contract and use its final version.")
        assert len(seen) == 5 and len(set(seen)) == 1
        arguments = json.loads(seen[0])["function"]["parameters"]
        contracts = arguments["properties"]["contracts_used"]
        assert "contracts_used" not in arguments["required"] and "没有则省略" in contracts["description"]
        assert contracts["additionalProperties"] == {"type": "integer", "minimum": 1}
        assert [row["reason"] for row in runtime.log.query(type="report_rejected")] == [
            "unknown_contract", "contract_version",
        ]
        assert root.status == "done" and root.report.contracts_used == {"service": 2}
    finally:
        runtime.log.close()


def main() -> int:
    return run(
        "report verdict 自检",
        [
            ("旧结论仅供查阅", test_legacy_verdict_is_readable_but_cannot_be_submitted),
            ("FAIL 不算完成", test_fail_report_is_not_done),
            ("PASS 才算完成", test_pass_report_is_done),
            ("嵌套arguments不能默认PASS", test_nested_arguments_report_is_rejected),
            ("报告字段严格校验", test_report_rejects_missing_and_mistyped_fields),
            ("PASS自报保留外部限制", test_pass_can_preserve_external_limits_without_claiming_independent_acceptance),
            ("报告schema显式结论", test_report_schema_requires_explicit_verdict),
        ],
    )


if __name__ == "__main__":
    raise SystemExit(main())
