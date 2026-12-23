"""A present file does not satisfy a handoff for a different candidate."""
import runpy
from hashlib import sha256
from pathlib import Path
from threading import Event

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def test_batch_rejects_stale_handoff_and_starts_current_one(tmp_path):
    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "source.json").write_bytes(b'{"version":"B"}')
    workflow = WorkflowDef.from_dict({
        "name": "pinned-batch", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "report"], "can_spawn": ["page"]},
            "page": {"role": "consume its accepted handoff", "tools": ["report"]},
        },
    }, base_dir=tmp_path)
    children = [
        {"template": "page", "task": version,
         "required_inputs": [{"path": "source.json", "sha256": sha256(
             br'{"version":"A"}' if version == "old" else br'{"version":"B"}'
         ).hexdigest()}]}
        for version in ("old", "current")
    ]
    provider = FakeProvider(TemplateResponder({
        "root": [
            tool_chunks([("spawn_batch", {"wait": True, "children": children})]),
            tool_chunks([("report", {"verdict": "FAIL", "summary": "results recorded"})]),
        ],
        "page": [tool_chunks([("report", {"verdict": "PASS", "summary": "current input consumed"})])],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws, guard=Policy(ws.root).check)
    runtime.start("Use only the pinned handoff")
    assert [(w.task, w.status) for w in runtime.workers.values() if w.template == "page"] == [("current", "done")]
    rejected = runtime.log.query(type="spawn_rejected")
    assert len(rejected) == 1
    assert rejected[0]["path"] == "source.json" and "sha256" in rejected[0]["detail"]


def test_pinned_handoff_is_checked_again_after_queueing(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "candidate.txt").write_bytes(b"first candidate")
    (workspace.root / "stable.txt").write_bytes(b"stable")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "queued-pins",
        "entry": "root",
        "limits": {"shared_workspace": True, "max_concurrent": 1},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "wait_workers", "write_file", "report"],
                     "can_spawn": ["blocker", "page"]},
            "blocker": {"role": "occupy the first slot", "tools": ["report"]},
            "page": {"role": "consume a pinned file", "tools": ["report"]},
        },
    }, tmp_path, known_tools=set(tools))
    children = [{"template": "blocker", "task": "Hold the slot"}]
    for path, content in (("candidate.txt", b"first candidate"), ("stable.txt", b"stable")):
        children.append({
            "template": "page", "task": path,
            "required_inputs": [{"path": path, "sha256": sha256(content).hexdigest()}],
        })
    hold_slot = Event()
    waiting = tool_chunks([("wait_workers", {})])
    finished = tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])
    script = TemplateResponder({
        "root": [
            tool_chunks([("spawn_batch", {"children": children, "wait": False})]),
            tool_chunks([("write_file", {"path": "candidate.txt", "content": "new candidate"})]),
            waiting,
            finished,
        ],
        "blocker": [finished],
        "page": [finished, finished, finished],
    })

    def respond(messages):
        result = script(messages)
        if "模板 blocker，" in messages[0]["content"]:
            assert hold_slot.wait(5)
        elif result is waiting:
            hold_slot.set()
        return result

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    try:
        runtime.start("Use the pinned contents or fail the affected task.")
        stale = runtime.workers["n003-page"]
        assert stale.status == "failed"
        assert "candidate.txt" in stale.report.summary
        done, = runtime.log.query(type="worker_done", worker_id=stale.id)
        assert done["reason"] == "input_handoff_invalidated"
        assert not runtime.log.query(type="round_start", worker_id=stale.id)
        assert runtime.workers["n004-page"].status == "done"

        assert runtime.load_worker_state(stale.id)["round"] == 0
        assert runtime.resume_worker(stale.id).status == "failed"
        assert not runtime.log.query(type="round_start", worker_id=stale.id)

        candidate = workspace.root / "candidate.txt"
        candidate.write_bytes(b"first candidate")
        assert runtime.resume_worker(stale.id).status == "done"
        candidate.write_bytes(b"updated after the initial start")
        assert runtime.resume_worker(stale.id).status == "done"
    finally:
        hold_slot.set()
        runtime.log.close()


def test_early_handoff_accepts_page_while_service_is_booting(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples/scaffold-handoff/run_case.py"
    measure = runpy.run_path(str(example))["measure"]
    control = measure(tmp_path / "terminal", "terminal")
    early = measure(tmp_path / "early", "early")
    for result in (control, early):
        assert result["missing_reference_blocked"] and not result["visual_worker_created"]
        assert result["pinned_page_dispatch"] and result["root_verdict"] == "FAIL"
        assert not result["provider_errors"]
        assert result["stage_seconds"]["code"] <= result["early_handoff_seconds"]
    assert early["early_handoff_seconds"] <= early["page_started_seconds"]
    assert early["page_started_seconds"] <= early["stage_seconds"]["page_accepted"] < early["stage_seconds"]["service"]
    assert control["stage_seconds"]["service"] < control["page_started_seconds"]
    assert early["page_sha256"] == control["page_sha256"]


def test_early_handoff_can_verify_service_without_restarting_it(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples/scaffold-handoff/run_case.py"
    result = runpy.run_path(str(example))["measure"](tmp_path, "early", scoped_service=True)
    assert result["stage_seconds"]["page_accepted"] < result["stage_seconds"]["service"]
    assert result["startup_runs"] == 1
    assert result["service_verified_seconds"] >= result["stage_seconds"]["service"]
    assert result["scaffold_status"] == "done"
    assert result["root_verdict"] == "FAIL" and not result["provider_errors"]
