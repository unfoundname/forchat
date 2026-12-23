"""A downstream dispatch can require the producer's current published receipt."""
import json
from threading import Event

import pytest

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.check_receipt import published_check_receipt_view
from forchat.primitives.run_delivery import RunDeliveryProjection
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


@pytest.mark.parametrize("scenario", [
    "current", "changed-reference", "wrong-delivery", "wrong-files", "read-denied", "unpublished",
    "missing-receipt", "changed-before-start", "changed-after-start",
    "optional-current", "optional-changed-before-start", "partial-receipt",
])
def test_receipt_preflight_isolates_the_requested_branch(tmp_path, scenario):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    for name, text in (("candidate.txt", "approved"), ("reference.txt", "reference"), ("check.py", "print('ok')\n")):
        (workspace.root / name).write_text(text, encoding="utf-8")
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["candidate.txt"],
             "baseline_files": ["reference.txt"]}
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "receipt-handoff", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "can_spawn": ["checker", "consumer", "independent"],
                     "tools": ["spawn", "spawn_batch", "read_worker_report", "report"]},
            "checker": {"role": "check", "tools": ["run_checks", "report"], "check_scope": scope,
                        "require_checks": True},
            "consumer": {"role": "use candidate", "tools": ["report"],
                         "require_check_receipt": not scenario.startswith("optional-")},
            "independent": {"role": "independent", "tools": ["report"]},
        },
    }, tmp_path, known_tools=set(tools))
    received = []
    published = []

    def respond(messages):
        system = messages[0]["content"]
        replies = [item["content"] for item in messages if item["role"] == "tool"]
        accept = ("report", {"verdict": "PASS", "summary": "done"})
        if "模板 checker，" in system:
            if replies:
                verdict = "FAIL" if scenario == "partial-receipt" else "PASS"
                return tool_chunks([("report", {"verdict": verdict, "summary": "checked",
                                               "include_check_receipt": scenario != "unpublished"})])
            return tool_chunks([("run_checks", scope)])
        if "模板 consumer，" in system:
            received.append(system)
            if scenario == "changed-after-start":
                if replies:
                    return tool_chunks([("report", {"verdict": "FAIL", "summary": "receipt stale"})])
                (workspace.root / "reference.txt").write_text("changed", encoding="utf-8")
            return tool_chunks([accept])
        if "模板 independent，" in system:
            return tool_chunks([accept])
        if not replies:
            return tool_chunks([("spawn", {"template": "checker", "task": "verify", "wait": True})])
        if len(replies) == 1:
            return tool_chunks([("read_worker_report", {"worker_id": "n002-checker"})])
        if len(replies) == 2:
            issued = json.loads(replies[-1])
            published.append(issued)
            receipt = issued.get("check_receipt") or {"delivery": issued["delivery"], "baseline": "0" * 64}
            request = {"worker_id": issued["worker_id"], "delivery": receipt["delivery"],
                       "baseline": receipt["baseline"], "candidate_files": ["candidate.txt"]}
            if scenario == "changed-reference":
                # The external edit bypasses tool-level receipt invalidation.
                (workspace.root / "reference.txt").write_text("changed", encoding="utf-8")
            elif scenario == "wrong-delivery":
                request["delivery"] += 1
            elif scenario == "wrong-files":
                request["candidate_files"] = ["reference.txt"]
            consumer = {"template": "consumer", "task": "consume", "paths": ["deliverable.txt"]}
            if scenario != "missing-receipt":
                consumer["required_check_receipt"] = request
            children = [consumer, {"template": "independent", "task": "proceed"}]
            return tool_chunks([("spawn_batch", {"children": children, "wait": True})])
        return tool_chunks([accept])

    policy = Policy(workspace.root)

    def guard(tool, raw, scope):
        if scenario == "read-denied" and tool == "read" and scope and json.loads(raw).get("path") == "candidate.txt":
            return "child cannot read candidate"
        return policy.check(tool, raw, scope)

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=guard)
    if scenario.endswith("changed-before-start"):
        start = runtime._run_child_worker

        def start_after_change(worker, resume=None):
            if worker.template == "consumer":
                (workspace.root / "reference.txt").write_text("changed", encoding="utf-8")
            start(worker, resume)

        runtime._run_child_worker = start_after_change
    try:
        root = runtime.start("Hand off approved files.")
        created = {worker.template: worker for worker in runtime.workers.values()}
        assert created["independent"].status == "done"
        assert created["checker"].status == ("failed" if scenario == "partial-receipt" else "done")
        if scenario in ("unpublished", "partial-receipt"):
            result = runtime._tool_wait_workers(root, workflow.workers["root"], {
                "worker_ids": [created["checker"].id], "include_receipts": True,
            })
            receipts = json.loads(result.splitlines()[0].removeprefix("@@CHECK_RECEIPTS "))
            if scenario == "unpublished":
                assert receipts == {}
                assert "check_receipt" not in published[0]
                assert "include_check_receipt" in published[0]["check_receipt_note"]
            else:
                assert receipts == {created["checker"].id: published[0]["check_receipt"]}
        if scenario in ("current", "optional-current"):
            assert created["consumer"].status == "done"
            proof = created["consumer"].dispatch_preflight
            assert proof["check_receipt"]["worker_id"] == created["checker"].id
            assert proof["inputs"]["candidate.txt"]["sha256_at_dispatch"] == proof["check_receipt"]["candidate_files"]["candidate.txt"]
            assert proof["check_receipt_state"]["baseline_files"] == ["reference.txt"]
            assert received and '"check_receipt"' in received[0]
            if scenario == "optional-current":
                (workspace.root / "reference.txt").write_text("updated after admission", encoding="utf-8")
                assert runtime.resume_worker(created["consumer"].id).status == "done"
        elif scenario.endswith("changed-before-start"):
            consumer = created["consumer"]
            assert consumer.status == "failed" and not received
            done, = runtime.log.query(type="worker_done", worker_id=consumer.id)
            assert done["reason"] == "check_handoff_invalidated"
        elif scenario == "changed-after-start":
            consumer = created["consumer"]
            assert consumer.report.verdict == "FAIL"
            rejected, = runtime.log.query(type="report_rejected", worker_id=consumer.id)
            assert rejected["reason"] == "check_handoff_invalidated"
        else:
            assert "consumer" not in created
            denied, = runtime.log.query(type="spawn_rejected")
            assert denied["reason"] == {
                "read-denied": "input_unavailable",
                "missing-receipt": "check_receipt_required",
            }.get(scenario, "check_receipt_unavailable")
    finally:
        runtime.log.close()


@pytest.mark.parametrize(("late_event", "late_delivery"), [
    (None, None), ("checks_result", 1), ("checks_invalidated", 1), ("checks_invalidated", 2),
])
def test_rechecking_on_the_same_worker_invalidates_the_previous_delivery(tmp_path, late_event, late_delivery):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "candidate.txt").write_text("first", encoding="utf-8")
    (workspace.root / "check.py").write_text("print('checked')\n", encoding="utf-8")
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["candidate.txt"]}
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "receipt-recheck", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "can_spawn": ["checker", "consumer"],
                     "tools": ["spawn", "spawn_batch", "read_worker_report", "write_file", "wait_workers", "report"]},
            "checker": {"role": "check", "tools": ["run_checks", "report"], "check_scope": scope,
                        "require_checks": True},
            "consumer": {"role": "use candidate", "tools": ["report"]},
        },
    }, tmp_path, known_tools=set(tools))
    accepted = ("report", {"verdict": "PASS", "summary": "checked", "include_check_receipt": True})
    checker_turns = iter([[("run_checks", scope)], [accepted]] * 2)
    seen = []

    def respond(messages):
        system = messages[0]["content"]
        success = ("report", {"verdict": "PASS", "summary": "done"})
        if "模板 checker，" in system:
            return tool_chunks(next(checker_turns))
        if "模板 consumer，" in system:
            return tool_chunks([success])
        replies = [item["content"] for item in messages if item["role"] == "tool"]
        source = {"worker_id": "n002-checker"}
        read = ("read_worker_report", source)
        if not replies:
            return tool_chunks([("spawn", {"template": "checker", "task": "verify first", "wait": True})])
        if len(replies) == 1:
            return tool_chunks([read])
        if len(replies) == 2:
            return tool_chunks([
                ("write_file", {"path": "candidate.txt", "content": "second"}),
                ("send_worker", {**source, "message": "verify second"}),
                ("wait_workers", {"worker_ids": [source["worker_id"]], "timeout_seconds": 10}),
                read,
            ])
        if len(replies) == 6:
            old, new = (json.loads(replies[i])["check_receipt"] for i in (1, 5))
            seen.extend((old, new))
            ref = {**source, "baseline": new["baseline"], "candidate_files": ["candidate.txt"]}
            children = [{"template": "consumer", "task": task,
                         "required_check_receipt": {**ref, "delivery": delivery}}
                        for task, delivery in (("old", old["delivery"]), ("current", new["delivery"]))]
            return tool_chunks([("spawn_batch", {"children": children, "wait": True})])
        return tool_chunks([success])

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    try:
        assert runtime.start("Recheck before dispatch.").status == "done"
        assert [row["delivery"] for row in seen] == [1, 2]
        assert seen[0]["candidate_files"] != seen[1]["candidate_files"]
        denied, = runtime.log.query(type="spawn_rejected")
        assert denied["reason"] == "check_receipt_unavailable" and "交付轮次" in denied["detail"]
        consumer, = (item for item in runtime.workers.values() if item.template == "consumer")
        assert consumer.task == "current" and consumer.dispatch_preflight["check_receipt"]["delivery"] == 2
        checker_id = "n002-checker"
        if late_event:
            first_check = runtime.log.query(type="checks_result", worker_id=checker_id)[0]
            fields = {"passed": True, "receipt": first_check["receipt"]} if late_event == "checks_result" else {}
            runtime.log.append(late_event, worker_id=checker_id, delivery=late_delivery, **fields)
        runtime.log.close()

        restored = Runtime(workflow, FakeProvider([]), runtime.dir, workspace=workspace, external_tools=tools)
        try:
            checker = restored.workers[checker_id]
            assert checker.delivery == 2 and checker.report.check_receipt == seen[1]
            assert published_check_receipt_view(checker) == (None if late_delivery == 2 else seen[1])
        finally:
            restored.log.close()
    finally:
        runtime.log.close()


def test_worker_retry_keeps_current_proof_in_run_journal(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "candidate.txt").write_text("ready", encoding="utf-8")
    (workspace.root / "check.py").write_text("print('checked')\n", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "same-delivery-proof", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {"root": {"role": "check", "tools": ["run_checks", "report"],
                              "check_scope": {"checks": [{"script": "check.py"}], "candidate_files": ["candidate.txt"]},
                              "require_checks": True, "retries": 1}},
    }, tmp_path, known_tools=set(tools))
    responses = iter([tool_chunks([("run_checks", {})]), None, tool_chunks([("report", {
        "verdict": "PASS", "summary": "checked", "include_check_receipt": True,
    })])])

    def respond(messages):
        response = next(responses)
        if response is None:
            raise ValueError("provider did not produce a response")
        return response

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        root = runtime.start("Keep the evidence after a model retry.")
        assert root.report.verdict == "PASS" and published_check_receipt_view(root)
        assert len(runtime.log.query(type="worker_retry", worker_id=root.id)) == 1
        event, = runtime.log.query(type="checks_result", worker_id=root.id)
        projection = RunDeliveryProjection()
        for row in runtime.log.iter_events():
            projection.apply(row)
        assert projection.current_check_state(root.id, root.delivery) == event["receipt"]
    finally:
        runtime.log.close()


def test_reserved_followup_withholds_the_previous_receipt_until_recheck(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "candidate.txt").write_text("candidate", encoding="utf-8")
    (workspace.root / "check.py").write_text("print('checked')\n", encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "pending-recheck",
        "entry": "root",
        "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "can_spawn": ["checker", "consumer"],
                     "tools": ["spawn", "read_worker_report", "wait_workers", "report"]},
            "checker": {"role": "check", "tools": ["run_checks", "report"], "require_checks": True,
                        "check_scope": {"checks": [{"script": "check.py"}], "candidate_files": ["candidate.txt"]}},
            "consumer": {"role": "use the signed candidate", "tools": ["report"], "require_check_receipt": True},
        },
    }, tmp_path, known_tools=set(tools))
    accepted = tool_chunks([("report", {"verdict": "PASS", "summary": "checked", "include_check_receipt": True})])
    finished = tool_chunks([("report", {"verdict": "PASS", "summary": "consumed"})])
    provider = FakeProvider(TemplateResponder({
        "checker": [tool_chunks([("run_checks", {})]), accepted] * 2,
        "consumer": [finished, finished],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    root = runtime._create_worker("root", "coordinate", None, 0)
    runtime._run_active = True
    first_checked, release = Event(), Event()
    run_hooks = runtime._run_hooks

    def hold_first_completion(worker, when):
        if worker.template == "checker" and worker.delivery == 1 and when == "on_done":
            first_checked.set()
            assert release.wait(5)
        run_hooks(worker, when)

    runtime._run_hooks = hold_first_completion
    template = workflow.workers["root"]
    source = {"worker_id": "n002-checker"}

    def read():
        return json.loads(runtime._tool_read_worker_report(root, template, source))

    def dispatch(proof):
        return runtime._tool_spawn(root, template, {
            "template": "consumer", "task": "consume", "wait": True,
            "required_check_receipt": {**source, "delivery": proof["delivery"],
                                       "baseline": proof["baseline"], "candidate_files": list(proof["candidate_files"])},
        })

    try:
        runtime._tool_spawn(root, template, {"template": "checker", "task": "verify", "wait": False})
        assert first_checked.wait(5)
        original = read()["check_receipt"]
        assert runtime.post_message(source["worker_id"], "Recheck the candidate.", sender=root.id)
        during_recheck = read()
        refused = dispatch(original)
        release.set()
        runtime._tool_wait_workers(root, template, {"worker_ids": [source["worker_id"]], "timeout_seconds": 5})
        latest = read()["check_receipt"]

        assert "check_receipt" not in during_recheck
        assert "新一轮" in during_recheck["check_receipt_note"]
        assert "新一轮" in refused
        assert original["delivery"] == 1 and latest["delivery"] == 2
        dispatch(latest)
        consumer, = (worker for worker in runtime.workers.values() if worker.template == "consumer")
        assert consumer.status == "done"
    finally:
        release.set()
        runtime.scheduler.shutdown()
        runtime.log.close()
