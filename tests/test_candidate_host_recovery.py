import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from forchat.primitives.runtime_launch import recover_launch_context
from forchat.primitives.worker_events import project_worker_events, worker_display_status
from forchat.recovery import _interrupted_check
from forchat.workflows.review_handoff import committed_in_delivery
from forchat.workflows.runtime_followup import FollowupMixin


@pytest.mark.parametrize("kinds,eligible", [
    ([],False), (["worker_created"],True), (["worker_created","pause_requested"],False),
    (["worker_created","pause_requested","resume_requested"],True),
    (["worker_created","stop_all_requested"],False),
    (["worker_created","run_finished"],False),
    (["worker_created","run_finished","run_resumed"],True),
])
def test_recovery_honors_last_control(kinds,eligible):
    assert _interrupted_check([{"type": kind} for kind in kinds]) is eligible


def test_updated_host_retries_a_host_fault_but_never_reopens_a_signed_or_stopped_run():
    created = {"type": "worker_created"}
    failed = {"type": "run_finished", "status": "failed"}
    assert not _interrupted_check([created, failed])
    assert _interrupted_check([created, failed], updated_host=True)
    assert not _interrupted_check([created, {"type":"stop_all_requested"}, failed], updated_host=True)
    assert not _interrupted_check([created, {"type":"run_finished","status":"done"}], updated_host=True)


def test_legacy_first_turn_recovers_only_repeatable_calls(tmp_path):
    def verify(): pass
    verify.repeatable_after_interruption = True
    worker = SimpleNamespace(id="n005",template="review",parent_id="root",delivery=1)
    template = SimpleNamespace(one_per_parent=True,can_spawn=[],hooks={},tools=["verify"])
    calls = [{"worker_id":"n005","type":"tool_call","tool":"verify"}]
    runtime = SimpleNamespace(dir=tmp_path,external={"verify":({},verify)},
                              log=SimpleNamespace(iter_events=lambda _:calls),
                              wf=SimpleNamespace(workers={"review":template}))
    row = {"created":{"launch_context_sha256":None}}
    evidence = (set(),{"n005"},set(),set())
    assert recover_launch_context(runtime,worker,row,evidence)==[]
    calls.append({"worker_id":"n005","type":"tool_call","tool":"write_file"})
    assert recover_launch_context(runtime,worker,row,evidence) is None


def test_repeated_assignment_routes_to_original_worker_after_restore():
    child = SimpleNamespace(id="n005",parent_id="root",template="review",status="failed",delivery=1)
    root = SimpleNamespace(id="root")
    runtime = SimpleNamespace(_lock=threading.RLock(),workers={"n005":child},log=Mock(),
                              _followups={},_tool_send_worker=Mock(return_value="已发送"))
    result,worker_id = FollowupMixin._reuse_child(runtime,root,None,"review","复验提交 ab12345","owner:root:review",False,False)
    assert worker_id=="n005" and result=="已发送"
    runtime._tool_send_worker.assert_called_once_with(root,None,{"worker_id":"n005","after_delivery":1,"message":"复验提交 ab12345"})


@pytest.mark.parametrize("stop_actor", ["parent", "host", "both", "running", "changed_candidate", "changed_scope"])
def test_retry_stopped_read_only_review_via_spawn(tmp_path, monkeypatch, stop_actor):
    import json

    from forchat.policy import Policy
    from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
    from forchat.providers import FakeProvider
    from forchat.tool_bridge import build

    workspace = RunWorkspace.at(tmp_path / "workspace")
    project = workspace.root
    (project / "check.py").write_text("print('verified')", encoding="utf8")
    (project / "view.tsx").write_text("export const loaded = true", encoding="utf8")
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "review-recovery", "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Coordinate review", "tools": ["spawn", "stop_worker", "report"], "can_spawn": ["review"]},
            "review": {"role": "Verify", "one_per_parent": True, "dispatch_acceptance": "review",
                       "require_checks": True, "require_dispatch_check_scope": True,
                       "tools": ["run_checks", "report"]},
        },
    }, tmp_path, known_tools=set(tools))
    rt = Runtime(definition, FakeProvider([]), tmp_path / "run", workspace=workspace,
                 external_tools=tools, guard=Policy(project).check)
    lead = rt._create_worker("lead", "Coordinate", parent=None, depth=0)
    rt._root_id = lead.id
    rt._run_active = True
    monkeypatch.setattr(rt, "_submit", lambda worker: setattr(worker, "status", "running"))

    def call(tool, **args):
        rt._execute_tool(lead, definition.workers["lead"],
                         {"name": tool, "arguments": json.dumps(args)}, [])

    packet = {"template": "review", "task": "Review current candidate", "check_scope": {
        "checks": [{"script": "check.py", "name": "load"}], "candidate_files": ["view.tsx"],
    }, "acceptance_cases": [{"name": "load", "setup": "open page", "expected": "loaded"}]}
    try:
        call("spawn", **packet)
        original, = [w for w in rt.workers.values() if w.parent_id == lead.id]
        if stop_actor in ("host", "both"):
            rt.force_stop(original.id)
        if stop_actor not in ("host", "running"):
            call("stop_worker", worker_id=original.id)
        if stop_actor != "running":
            rt._finish(original, "stopped", reported=False)
        if stop_actor == "changed_candidate":
            (project / "view.tsx").write_text("export const loaded = false", encoding="utf8")
        if stop_actor == "changed_scope":
            packet = {**packet, "check_scope": {**packet["check_scope"], "timeout_seconds": 5}}
        call("spawn", **packet)
        reviews = [w for w in rt.workers.values() if w.parent_id == lead.id]
        if stop_actor == "parent":
            _, new = reviews
            assert original.status == "killed" and original.report is not None
            assert new.scope == original.scope and new.check_scope == original.check_scope
            assert new.dispatch_preflight == original.dispatch_preflight
            replaced, = rt.log.query(type="worker_replaced")
            assert (replaced["old"], replaced["new"], replaced["by"]) == (original.id, new.id, lead.id)
            call("spawn", **packet)
        else:
            assert reviews == [original]
        assert len(rt.log.query(type="worker_created")) == len(reviews) + 1
    finally:
        rt.scheduler.shutdown()
        rt.log.close()


def test_development_handoff_stays_pending_until_matching_commit_is_accepted():
    commit = "a"*40
    events = [{"type":"worker_created","worker_id":"dev","template":"development"},
              {"type":"worker_started","worker_id":"dev"},
              {"type":"worker_done","worker_id":"dev","status":"done"},
              {"type":"report","worker_id":"dev","report":{"verdict":"PASS","review_commit":commit}}]
    view = project_worker_events(events)
    assert worker_display_status(view.workers["dev"])=="awaiting_acceptance"
    project_worker_events([{"type":"handoffs_accepted","commits":{"dev":"b"*40}}],view)
    assert worker_display_status(view.workers["dev"])=="awaiting_acceptance"
    project_worker_events([{"type":"handoffs_accepted","commits":{"dev":commit}}],view)
    assert worker_display_status(view.workers["dev"])=="done"


def test_reading_a_commit_or_another_workers_commit_is_not_handoff_proof():
    base = {"tool":"git","worker_id":"dev","delivery":1,"tool_call_id":"call"}
    call = {**base,"type":"tool_call","arguments":{"args":["log"]}}
    result = {**base,"type":"tool_result","result":"[main abc1234] work"}
    worker = SimpleNamespace(id="dev",delivery=1)
    events = [call,result]
    runtime = SimpleNamespace(log=SimpleNamespace(iter_events=lambda _:events))
    assert not committed_in_delivery(runtime,worker,"abc1234"+"0"*33)
    call["arguments"]["args"]=["commit","-m","work"]
    assert committed_in_delivery(runtime,worker,"abc1234"+"0"*33)
    result["worker_id"]="other"
    assert not committed_in_delivery(runtime,worker,"abc1234"+"0"*33)
