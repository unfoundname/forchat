"""The coordinator can recover every finding from a long, version-bound handoff."""
import json

from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.report_read import read_report, worker_report_context
from forchat.primitives.types import Report, WorkerInstance
from forchat.providers import FakeProvider, tool_chunks
from forchat.secrets_runtime import secret_scope
from forchat.text import TOOL_RESULT_CONTEXT_CHARS
from forchat.workflows.runtime_specs import TOOL_SPECS


def test_parent_reads_all_findings_and_evidence_through_model_tool_messages(tmp_path):
    findings = [f"BUG-{i:02d} " + "验收路径 " * 260 for i in range(16)]
    findings[4] += ('证据"\\\n\t💡' * 4000)
    evidence = [f"case-{i}: {findings[i][:12]}" for i in range(16)]
    source = {"unresolved": findings, "evidence": evidence}
    workflow = WorkflowDef.from_dict({
        "name": "long-handoff", "entry": "root", "workers": {
            "root": {"role": "collect findings", "can_spawn": ["inspector"],
                     "tools": ["spawn", "send_worker", "wait_workers", "read_worker_report", "report"],
                     "context_tokens": 200000, "max_rounds": 80},
            "inspector": {"role": "inspect the candidate", "tools": ["report"]},
        },
    }, tmp_path)
    viewed = {field: [""] * len(rows) for field, rows in source.items()}
    inspector_id = "n002-inspector"
    first = {"worker_id": "n002"}  # The numbered ID shown to the coordinator.
    starts = {}
    stale_cursor = {}
    deliveries = 0
    rejection = []

    def respond(messages):
        nonlocal deliveries
        if "模板 inspector，" in messages[0]["content"]:
            deliveries += 1
            body = source if deliveries == 1 else {"unresolved": ["new candidate"]}
            return tool_chunks([("report", {"summary": "Findings", "verdict": "FAIL", **body})])
        if messages[-1]["role"] != "tool":
            return tool_chunks([("spawn", {"template": "inspector", "task": "Inspect.", "wait": True}),
                                ("read_worker_report", first)])
        raw = messages[-1]["content"]
        if raw.startswith("错误"):
            rejection.append(raw)
            return tool_chunks([("report", {"summary": "Read the full lists.", "verdict": "PASS"})])
        data = json.loads(raw)
        if data.get("details_truncated"):
            assert data["delivery"] == 1
            assert {field: page["total"] for field, page in data["pages"].items()} == {
                field: len(rows) for field, rows in source.items()}
            starts.update({field: page["next"] for field, page in data["pages"].items()})
            return tool_chunks([("read_worker_report", starts["unresolved"])])
        assert len(raw) <= TOOL_RESULT_CONTEXT_CHARS
        assert data["delivery"] == 1 and data["entries"]
        for entry in data["entries"]:
            items = viewed[data["field"]]
            assert len(items[entry["index"]]) == entry["start"]
            items[entry["index"]] += entry["text"]
        if data["next"]:
            stale_cursor.update(data["next"])
            return tool_chunks([("read_worker_report", data["next"])])
        if data["field"] == "unresolved":
            return tool_chunks([("read_worker_report", starts["evidence"])])
        return tool_chunks([("send_worker", {"worker_id": inspector_id, "message": "Inspect the new candidate."}),
                            ("wait_workers", {"worker_ids": [inspector_id]}),
                            ("read_worker_report", stale_cursor)])

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run")
    try:
        result = runtime.start("Collect findings for the original candidate.")
        assert result.report.verdict == "PASS", result.report.summary
        assert viewed == source
        assert deliveries == 2 and len(rejection) == 1 and "轮次" in rejection[0]
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_read_worker_report_keeps_explicit_template_and_delivery_identity(tmp_path):
    definition = WorkflowDef.from_dict({
        "name": "report-address", "entry": "root",
        "workers": {"root": {"role": "review", "tools": ["read_worker_report", "report"]}},
    }, tmp_path)
    runtime = Runtime(definition, FakeProvider([]), tmp_path / "run")
    target = WorkerInstance(id="n018-ui_page_lead", template="ui_page_lead", task="verify",
                            report=Report("n018-ui_page_lead", "done", "verified"))
    runtime.workers[target.id] = target
    def read(worker_id):
        return runtime._tool_read_worker_report(target, definition.workers["root"], {"worker_id": worker_id})
    try:
        assert json.loads(read("n018"))["worker_id"] == target.id
        mismatch = read("n018-fixer")
        assert mismatch.startswith("错误") and target.id in mismatch and "verified" not in mismatch
        assert read("n01").startswith("错误")
        runtime.workers["n018-inspector"] = WorkerInstance(id="n018-inspector", template="inspector", task="review")
        assert read("n018").startswith("错误")
        assert json.loads(read(target.id))["worker_id"] == target.id
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_invalid_page_offsets_and_redaction_precede_chunking():
    wid = "inspector"
    secret = "test-only-redacted-marker"
    value = "x" * (TOOL_RESULT_CONTEXT_CHARS - 141) + secret + "tail" * 250
    target = WorkerInstance(id=wid, template=wid, task="inspect",
                            report=Report(wid, "failed", "fail", unresolved=[value]))
    args = {"worker_id": wid, "field": "unresolved", "delivery": target.delivery}
    with secret_scope({"SAMPLE": secret}):
        page = json.loads(read_report(target, args, False))
        assert page["next"]
        rest = json.loads(read_report(target, page["next"], False))
        combined = page["entries"][0]["text"] + rest["entries"][0]["text"]
        assert combined == value.replace(secret, "«redacted»")
        assert rest["next"] is None
    for change in ({"offset": -1}, {"char_offset": True}, {"field": "check_receipt"},
                   {"offset": 1, "char_offset": 4}, {"char_offset": len(value) + 1}):
        assert read_report(target, {**args, **change}, False).startswith("错误")


def test_clipped_workbench_report_keeps_current_stage_receipts():
    receipts = {"build": {"ok": True, "delivery": 2, "source_commit": "1" * 40,
                          "outputs": {"dist/program": "a" * 64}},
                "test": {"ok": True, "delivery": 2, "prior": {"build": "b" * 64}, "exit_code": 0}}
    wid = "n002-workbench"
    target = WorkerInstance(id=wid, template="workbench", task="verify", delivery=2,
                            report=Report(wid, "done", "build report " * 2500,
                                          stage_receipts=receipts, evidence=["test output"],
                                          contracts_used={"frontend-api": 3}))
    full = read_report(target, {"worker_id": wid}, False)
    projected = worker_report_context(full, TOOL_RESULT_CONTEXT_CHARS)
    assert len(projected) <= TOOL_RESULT_CONTEXT_CHARS
    data = json.loads(projected)
    assert data["details_truncated"] and data["delivery"] == 2
    assert data["stage_receipts"] == receipts
    assert data["contracts_used"] == {"frontend-api": 3}
    assert set(data["pages"]) == {"evidence"}


def test_clipped_partial_report_keeps_observed_checkout_without_signing_it():
    wid = "n003-slice"
    revision = {"base": "1" * 40, "head": "2" * 40, "branch": "forchat/slice",
                "checkout": ".worktrees/slice", "last_check_status": "failed"}
    target = WorkerInstance(id=wid, template="slice", task="verify", report=Report(
        wid, "failed", "blocked " * 2000, verdict="PARTIAL", slice_revision={**revision, "unresolved": ["long note"]},
    ))
    full = read_report(target, {"worker_id": wid}, False)
    projected = json.loads(worker_report_context(full, TOOL_RESULT_CONTEXT_CHARS))
    assert projected["details_truncated"] and projected["verdict"] == "PARTIAL"
    assert projected["slice_revision"] == revision and "source_commit" not in projected


def test_oversized_stage_receipts_page_without_losing_hashes_or_leaking_secrets():
    secret = 'private"marker'
    outputs = {f"dist/bundle-{i}.js": f"{i:064x}" for i in range(250)}
    outputs[f"dist/{secret}.js"] = "f" * 64
    receipts = {"build": {"ok": True, "delivery": 1, "source_commit": "1" * 40, "outputs": outputs},
                "test": {"ok": True, "delivery": 1, "prior": {"build": "b" * 64}, "exit_code": 0}}
    wid = "n002-workbench"
    target = WorkerInstance(id=wid, template="workbench", task="verify",
                            report=Report(wid, "done", "signed stages", stage_receipts=receipts))
    fields = TOOL_SPECS["read_worker_report"]["function"]["parameters"]["properties"]["field"]["enum"]
    assert "stage_receipts" in fields
    with secret_scope({"SAMPLE": secret}):
        full = read_report(target, {"worker_id": wid}, False)
        assert f"dist/{secret}.js" not in json.loads(full)["stage_receipts"]["build"]["outputs"]
        projected = worker_report_context(full, TOOL_RESULT_CONTEXT_CHARS)
        assert len(projected) <= TOOL_RESULT_CONTEXT_CHARS
        data = json.loads(projected)
        assert "stage_receipts" not in data
        page = data["pages"]["stage_receipts"]
        assert page["total"] == 2
        args = page["next"]
        entries = [""] * page["total"]
        pages = 0
        while args is not None:
            raw = read_report(target, args, False)
            assert len(raw) <= TOOL_RESULT_CONTEXT_CHARS
            result = json.loads(raw)
            for row in result["entries"]:
                assert len(entries[row["index"]]) == row["start"]
                entries[row["index"]] += row["text"]
            args = result["next"]
            pages += 1
        assert pages > 1
        recovered = {item["name"]: item["receipt"] for item in map(json.loads, entries)}
        redacted = {path.replace(secret, "«redacted»"): digest for path, digest in outputs.items()}
        assert recovered == {**receipts, "build": {**receipts["build"], "outputs": redacted}}
    target.delivery += 1
    assert read_report(target, page["next"], False).startswith("错误：报告交付轮次不匹配")
