"""Incomplete implementation reports should leave their owner able to act."""
from pathlib import Path
from threading import Event

import pytest

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def call(name, **arguments):
    return tool_chunks([(name, arguments)])


def report(verdict, summary, **arguments):
    return call("report", summary=summary, verdict=verdict, **arguments)


@pytest.mark.parametrize("incomplete", ["FAIL"])
def test_original_owner_repairs_before_parent_observes_terminal_delivery(tmp_path, incomplete):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "answer.txt").write_text("broken", encoding="utf-8")
    (workspace.root / "verify.py").write_text(
        "from pathlib import Path\nassert Path('answer.txt').read_text() == 'fixed'\n", encoding="utf-8"
    )
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "self-repair", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "report"], "can_spawn": ["author"]},
            "author": {"role": "Fix the answer.", "tools": ["edit_file", "run_checks", "report"],
                       "self_repair": True, "require_checks": True,
                       "hooks": {"on_report": [{"action": "notify", "sync": True}]}},
        },
    }, tmp_path, known_tools=set(tools))
    check = call("run_checks", checks=[{"script": "verify.py"}])
    provider = FakeProvider(TemplateResponder({
        "lead": [call("spawn", template="author", task="Repair the invalid answer.", wait=True),
                 report("PASS", "The corrected answer is available.")],
        "author": [check, report(incomplete, "Wrong answer.", unresolved=["The answer still says broken."]),
                   call("edit_file", path="answer.txt", old_string="broken", new_string="fixed"),
                   check, report("PASS", "Corrected and verified.")],
    }))
    runtime = Runtime(definition, provider, tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        root = runtime.start("Deliver a validated answer")
        child, = [w for w in runtime.workers.values() if w.parent_id == root.id]
        assert (workspace.root / "answer.txt").read_text() == "fixed"
        assert root.report.verdict == child.report.verdict == "PASS"
        assert child.delivery == 1
        assert [e["passed"] for e in runtime.log.query(type="checks_result", worker_id=child.id)] == [False, True]
        assert [e["report"]["verdict"] for e in runtime.log.query(type="report", worker_id=child.id)] == ["PASS"]
        assert len(runtime.log.query(type="worker_done", worker_id=child.id)) == 1
        assert [e["hook"] for e in runtime.log.query(type="hook_action", worker_id=child.id)] == ["on_report"]
        assert len(runtime.log.query(type="report_repair_requested", worker_id=child.id)) == 1
        assert not runtime.log.query(type="worker_followup_started")
    finally:
        runtime.log.close()


def test_root_can_delegate_repairs_after_incomplete_report(tmp_path):
    definition = WorkflowDef.from_dict({
        "name": "root-repair", "entry": "lead", "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "send_worker", "wait_workers", "report"],
                     "can_spawn": ["review", "owner"], "required_review": "review", "self_repair": True},
            "review": {"role": "Independently inspect.", "tools": ["report"]},
            "owner": {"role": "Provide correction.", "tools": ["report"]},
        },
    }, tmp_path)
    provider = FakeProvider(TemplateResponder({
        "lead": [call("spawn", template="owner", task="Implement the label.", wait=True),
                 call("spawn", template="review", task="Inspect.", wait=True),
                 report("FAIL", "The required label is wrong.", unresolved=["UI-1 needs a correction."]),
                 call("send_worker", worker_id="n002-owner", message="Correct UI-1.", after_delivery=1),
                 call("wait_workers", worker_ids=["n002-owner"]),
                 call("send_worker", worker_id="n003-review", message="Recheck UI-1.", after_delivery=1),
                 call("wait_workers", worker_ids=["n003-review"]),
                 report("PASS", "Correction delivered.")],
        "review": [report("FAIL", "Label mismatch.", unresolved=["UI-1"]), report("PASS", "UI-1 verified.")],
        "owner": [report("PASS", "Label implemented."), report("PASS", "UI-1 corrected.")],
    }))
    runtime = Runtime(definition, provider, tmp_path / "run")
    try:
        root = runtime.start("Address the inspection results")
        assert root.report.verdict == "PASS" and root.delivery == 1
        notices = [event for event in runtime.log.query(type="worker_message_queued", worker_id=root.id)
                   if event.get("sender") == "n003-review" and "UI-1" in event["text"]]
        assert len(notices) == 1 and "第 1 轮交回 FAIL" in notices[0]["text"]
        assert "直接 send_worker 给 n003-review，after_delivery=1" in notices[0]["text"]
        assert "恢复条件" not in notices[0]["text"]
        assert len(runtime.log.query(type="report_repair_requested", worker_id=root.id)) == 1
        assert [event["template"] for event in runtime.log.query(type="worker_created")] == ["lead", "owner", "review"]
        assert [(e["worker_id"], e["report"]["verdict"]) for e in runtime.log.query(type="report")] == [
            ("n002-owner", "PASS"), ("n003-review", "FAIL"), ("n002-owner", "PASS"),
            ("n003-review", "PASS"), (root.id, "PASS"),
        ]
    finally:
        runtime.log.close()


def test_evidenced_external_blocker_ends_delivery_and_later_followup_can_succeed(tmp_path):
    definition = WorkflowDef.from_dict({
        "name": "blocked", "entry": "lead", "limits": {"shared_workspace": True}, "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "send_worker", "wait_workers", "report"],
                     "can_spawn": ["author"]},
            "author": {"role": "Verify the installation.", "tools": ["read", "report"], "self_repair": True},
        },
    }, tmp_path, known_tools=set(build()))
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "receipt.txt").write_text("Installation verified.", encoding="utf-8")
    restriction = "The isolated release VM is offline."
    blocker = {"reason": "The isolated environment is unavailable.",
               "evidence_quote": restriction, "resume_when": "Release VM is back online."}
    provider = FakeProvider(TemplateResponder({
        "lead": [call("spawn", template="author", task=restriction, wait=True),
                 call("send_worker", worker_id="n002-author", after_delivery=1,
                      message="Release VM is available. Verify installation."),
                 call("wait_workers", worker_ids=["n002-author"]), report("PASS", "Confirmed installation.")],
        "author": [report("FAIL", "Unable to verify installation.", unresolved=["Run on release VM."],
                          blocker=blocker),
                   report("FAIL", "I still need to verify installation.", unresolved=["Run installation."]),
                   call("read", path="receipt.txt"),
                   report("PASS", "Verified installation on release VM.")],
    }))
    runtime = Runtime(definition, provider, tmp_path / "run", external_tools=build(), workspace=workspace)
    try:
        root = runtime.start("Coordinate installation")
        assert root.report.verdict == "PASS"
        rows = runtime.log.query(type="report", worker_id="n002-author")
        assert [(row["delivery"], row["report"]["verdict"]) for row in rows] == [(1, "FAIL"), (2, "PASS")]
        requests = runtime.log.query(type="report_repair_requested", worker_id="n002-author")
        assert [e["delivery"] for e in requests] == [2]
        reads = [e for e in runtime.log.query(type="tool_result", worker_id="n002-author") if e["tool"] == "read"]
        assert len(reads) == 1 and "Installation verified." in reads[0]["result"]
    finally:
        runtime.log.close()


def test_root_blocker_cannot_abandon_active_child_or_cite_invented_evidence(tmp_path):
    release_child = Event()
    restriction = "The physical device lab is unavailable."
    task = f"Verify the offline package and the device. {restriction}"

    def blocked(quote):
        return report("FAIL", "Device verification is pending.", unresolved=["Verify the device."],
                      blocker={"reason": "Cannot test the device.", "evidence_quote": quote,
                               "resume_when": "The device becomes available."})

    root_calls = enumerate([
        call("spawn", template="owner", task="Verify offline package.", wait=False),
        blocked(restriction),
        call("wait_workers", worker_ids=["n002-owner"]),
        blocked("This invented receipt must not authorize closure."),
        blocked(restriction),
    ])

    def respond(messages):
        if "模板 owner，" in messages[0]["content"]:
            assert release_child.wait(5), "Root stopped before owner completed."
            return report("PASS", "Package verified.")
        index, turn = next(root_calls)
        if index == 2:  # Parent reached another turn after the premature blocker.
            release_child.set()
        return turn

    definition = WorkflowDef.from_dict({
        "name": "root-blocker", "entry": "lead", "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "wait_workers", "report"], "can_spawn": ["owner"],
                     "self_repair": True},
            "owner": {"role": "Verify package.", "tools": ["report"]},
        },
    }, tmp_path)
    runtime = Runtime(definition, FakeProvider(respond), tmp_path / "run")
    try:
        root = runtime.start(task)
        assert root.report.verdict == "FAIL"
        assert [e["worker_id"] for e in runtime.log.query(type="report")] == ["n002-owner", root.id]
        returns = [e for e in runtime.log.query(type="tool_result", worker_id=root.id) if e["tool"] == "report"]
        assert len(returns) == 3
    finally:
        release_child.set()
        runtime.log.close()


def test_blocker_keeps_observed_check_evidence_in_terminal_report(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "release_probe.py").write_text(
        "print('Release machine unavailable: no reserved environment')\nraise SystemExit(1)", encoding="utf-8",
    )
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "external-check", "entry": "lead", "workers": {
            "lead": {"role": "Verify the release.", "tools": ["run_checks", "report"], "self_repair": True},
        }, "limits": {"shared_workspace": True},
    }, tmp_path, known_tools=set(tools))
    quote = "Release machine unavailable: no reserved environment"
    provider = FakeProvider([
        call("run_checks", checks=[{"script": "release_probe.py"}]),
        report("FAIL", "Cannot start release verification.", unresolved=["Unverified package."],
               blocker={"reason": "No environment available.", "evidence_quote": quote,
                        "resume_when": "Reserve a release environment."}),
    ])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        root = runtime.start("Verify the final release")
        assert root.report.verdict == "FAIL"
        assert any(quote in item for item in root.report.evidence)
        blocked, = runtime.log.query(type="report_repair_blocked", worker_id=root.id)
        assert blocked["source"].startswith("run_checks@")
    finally:
        runtime.log.close()


def test_owner_cannot_turn_an_unrepaired_failure_into_pass(tmp_path):
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "repair", "entry": "author", "workers": {"author": {
            "role": "Implement", "tools": ["write_file", "bash", "report"], "self_repair": True,
        }},
    }, tmp_path, known_tools=set(tools))
    turns = FakeProvider([
        report("FAIL", "File missing"), report("PASS", "Changed my verdict"),
        call("bash", command=["python", "-c", "raise SystemExit(7)"]),
        report("PASS", "The command returned"),
        call("write_file", path="answer.txt", content="Now delivered"),
        report("PASS", "File delivered"),
    ])
    ws = RunWorkspace.at(tmp_path / "workspace")
    runtime = Runtime(definition, turns, tmp_path / "run", external_tools=tools, workspace=ws)
    try:
        root = runtime.start("Deliver a file")
        assert root.report.verdict == "PASS"
        assert [e["reason"] for e in runtime.log.query(type="report_rejected")] == ["repair_incomplete"] * 2
        assert (Path(root.workspace_path) / "answer.txt").read_text() == "Now delivered"
    finally:
        runtime.log.close()


def test_plain_goal_is_not_blocker_evidence_but_permission_denial_is(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    task = "Develop the application"
    denied = "access denied to release runner"
    def incomplete(quote):
        return report("FAIL", "Deployment pending", unresolved=["Release test"],
                      blocker={"reason": "Release runner inaccessible", "evidence_quote": quote,
                               "resume_when": "Release runner access restored"})

    definition = WorkflowDef.from_dict({
        "name": "release", "entry": "owner", "workers": {"owner": {
            "role": "Validate delivery", "self_repair": True, "tools": ["read", "report"],
        }},
    }, tmp_path, known_tools=set(build()))
    runtime = Runtime(definition, FakeProvider([incomplete(task), call("read", path="release.txt"),
                                                incomplete(denied)]), tmp_path / "run", workspace=workspace,
                      guard=lambda name, *_: denied if name == "read" else None, external_tools=build())
    try:
        worker = runtime.start(task)
        assert worker.report.verdict == "FAIL"
        assert len(runtime.log.query(type="report_repair_requested")) == 1
        denied_event, = runtime.log.query(type="tool_denied", worker_id=worker.id)
        blocked, = runtime.log.query(type="report_repair_blocked", worker_id=worker.id)
        source = f"tool_denied:read@{denied_event['ts']}"
        assert blocked["source"] == source
        assert f"{source}：{denied}" in worker.report.evidence
    finally:
        runtime.log.close()


def test_retry_after_provider_error_keeps_the_existing_repair_context(tmp_path):
    turns = 0

    def respond(messages):
        nonlocal turns
        turns += 1
        if turns == 1:
            return report("FAIL", "Need the answer")
        if turns == 2:
            raise RuntimeError("provider interrupted during repair")
        if turns == 3:
            assert any(m["role"] == "tool" and "本轮仍在进行" in m["content"] for m in messages)
            return call("write_file", path="answer.txt", content="restored")
        return report("PASS", "Delivered")

    definition = WorkflowDef.from_dict({
        "name": "retry", "entry": "author", "workers": {"author": {
            "role": "Implement", "tools": ["write_file", "report"], "self_repair": True, "retries": 1,
        }},
    }, tmp_path, known_tools=set(build()))
    runtime = Runtime(definition, FakeProvider(respond), tmp_path / "run", external_tools=build(),
                      workspace=RunWorkspace.at(tmp_path / "ws"))
    try:
        worker = runtime.start("Write the answer")
        assert worker.delivery == 1 and worker.report.verdict == "PASS"
        assert len(runtime.log.query(type="worker_retry")) == 1
        assert len(runtime.log.query(type="report_repair_requested")) == 1
    finally:
        runtime.log.close()


def test_missing_scope_is_routed_to_parent_and_child_can_hand_back_blocker(tmp_path, monkeypatch):
    from forchat.primitives import unscoped_checks

    monkeypatch.setattr(unscoped_checks, "_MAX_ENTRIES", 0)
    ws = RunWorkspace.at(tmp_path / "project")
    (ws.root / "verify.py").write_text("print('ok')", encoding="utf-8")
    tools = build()
    wf = WorkflowDef.from_dict({
        "name": "handoff", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {"lead": {"role": "coordinate", "can_spawn": ["owner"], "tools": ["spawn", "report"]},
                    "owner": {"role": "verify", "tools": ["run_checks", "report"],
                              "require_checks": True, "self_repair": True}},
    }, tmp_path, known_tools=set(tools))
    check = call("run_checks", checks=[{"script": "verify.py"}])
    quote = "脚本通过，但宿主无法核验整个工作区"
    partial = {"unresolved": ["missing bound scope", "untested path"]}
    provider = FakeProvider(TemplateResponder({
        "lead": [call("spawn", template="owner", task="Verify", wait=True), report("FAIL", "Needs rebinding")],
        "owner": [check, check, report("FAIL", "Blocked", **partial),
                  report("FAIL", "Blocked", blocker={"reason": "missing scope", "evidence_quote": quote,
                         "resume_when": "bind verify.py and candidate"}, **partial)],
    }))
    runtime = Runtime(wf, provider, tmp_path / "run", workspace=ws, external_tools=tools)
    try:
        root = runtime.start("Verify the project")
        child, = [w for w in runtime.workers.values() if w.parent_id == root.id]
        notices = [e for e in runtime.log.query(type="worker_message_queued", worker_id=root.id)
                   if "缺宿主可核验的范围" in e["text"]]
        assert len(notices) == 1
        assert child.report.verdict == "FAIL" and not child.report.check_receipt
        assert all(item in child.report.unresolved for item in partial["unresolved"])
        retry, = runtime.log.query(type="report_repair_requested", worker_id=child.id)
        assert quote in retry["reason"] and "evidence_quote" in retry["reason"]
    finally:
        runtime.log.close()
