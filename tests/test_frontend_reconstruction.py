"""Exercise the authoring entry point against the workflow's committed seed."""
import hashlib
import json
import re
import runpy
import shutil
from pathlib import Path

import pytest

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_history import worker_history
from forchat.tool_bridge import build
from forchat.workflow_validation import load_validation_plan

PACKAGE = Path(__file__).resolve().parents[1] / "examples/workflows/frontend-reconstruction"
SEED = PACKAGE / "cases/team/seed"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_prepare_builds_the_frozen_dispatch_used_by_the_example(tmp_path):
    workspace = tmp_path / "workspace"
    shutil.copytree(SEED, workspace)
    prepare = runpy.run_path(str(PACKAGE / "prepare_inputs.py"))["prepare"]
    intake = prepare(workspace, read_json(PACKAGE / "example.slices.json"))
    assert intake == read_json(SEED / "intake.json")
    assert (workspace / "dispatch.json").read_bytes() == (SEED / "dispatch.json").read_bytes()


def test_prepare_rejects_overlapping_ownership_before_writing_manifests(tmp_path):
    (tmp_path / "brief.md").write_text("Example", encoding="utf-8")
    task = {"task": "Build structure", "inputs": ["brief.md"], "outputs": ["index.html"]}
    prepare = runpy.run_path(str(PACKAGE / "prepare_inputs.py"))["prepare"]
    with pytest.raises(ValueError, match="exactly one owner"):
        prepare(tmp_path, {"slices": [task, task]})
    assert not (tmp_path / "dispatch.json").exists()


def test_prepare_keeps_ready_slices_when_another_reference_is_absent(tmp_path):
    (tmp_path / "brief.md").write_text("Example", encoding="utf-8")
    prepare = runpy.run_path(str(PACKAGE / "prepare_inputs.py"))["prepare"]
    prepare(tmp_path, {"slices": [
        {"task": "Build the shell", "inputs": ["brief.md"], "outputs": ["index.html"]},
        {"task": "Style the header", "inputs": ["missing.png"], "outputs": ["theme.css"]},
    ]})
    ready, missing = read_json(tmp_path / "dispatch.json")
    assert ready["required_inputs"][0]["path"] == "brief.md"
    assert len(ready["required_inputs"][0]["sha256"]) == 64
    assert missing["required_inputs"] == ["missing.png"]


def test_acceptance_must_cover_all_outputs_and_cannot_replace_its_checker(tmp_path):
    (tmp_path / "brief.md").write_text("Example", encoding="utf-8")
    (tmp_path / "verify.py").write_text("pass\n", encoding="utf-8")
    prepare = runpy.run_path(str(PACKAGE / "prepare_inputs.py"))["prepare"]
    source = {"slices": [{"task": "Build the shell", "inputs": ["brief.md"], "outputs": ["index.html"]}],
              "acceptance": {"checks": [{"script": "verify.py"}], "candidate_files": ["old.html"]}}
    with pytest.raises(ValueError, match="cover all declared outputs"):
        prepare(tmp_path, source)
    source["slices"][0]["outputs"] = ["verify.py"]
    source["acceptance"].pop("candidate_files")
    with pytest.raises(ValueError, match="separate from the frozen inputs"):
        prepare(tmp_path, source)
    assert not (tmp_path / "dispatch.json").exists()


def test_prepare_freezes_visual_scenarios_with_the_acceptance_inputs(tmp_path):
    (tmp_path / "brief.md").write_text("Example", encoding="utf-8")
    (tmp_path / "verify.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "reference.png").write_bytes(b"reference evidence")
    scenarios = tmp_path / "visual-review.json"
    scenarios.write_text('{"scenes":[{"state":"directory_open"}]}', encoding="utf-8")
    prepare = runpy.run_path(str(PACKAGE / "prepare_inputs.py"))["prepare"]
    source = {"slices": [{"task": "Build a directory", "inputs": ["brief.md"], "outputs": ["index.html"]}],
              "visual_review": scenarios.name}
    with pytest.raises(ValueError, match="visual_review requires acceptance"):
        prepare(tmp_path, source)
    source["acceptance"] = {"checks": [{"script": "verify.py"}], "baseline_files": ["reference.png"]}
    intake = prepare(tmp_path, source)
    pointer = {"path": scenarios.name, "sha256": hashlib.sha256(scenarios.read_bytes()).hexdigest()}
    assert intake["visual_review"] == pointer
    assert intake["acceptance"]["baseline_files"] == ["reference.png", scenarios.name]
    assert pointer in intake["acceptance_inputs"]
    assert {item["path"] for item in intake["acceptance_inputs"]} == {"verify.py", "reference.png", scenarios.name}
    assert source["acceptance"]["baseline_files"] == ["reference.png"]


def test_validation_plan_grades_receipt_consumer_in_the_team():
    tools = build()
    workflow = WorkflowDef.load(PACKAGE / "workflow.json", known_tools=set(tools))
    workers, team = load_validation_plan(PACKAGE / "validation.plan.json", workflow)
    assert set(workers) == {"implementation", "verification"}
    assert team[0].fixture.expected["report_artifacts"][-1] == "delivery.json"


def test_scrolled_worker_history_keeps_current_delivery_requirements(tmp_path):
    first = {"type": "worker_created", "worker_id": "leaf", "delivery": 1, "required_outputs": ["a.html"]}
    current = {**first, "type": "worker_followup_started", "delivery": 2, "required_outputs": ["b.html"]}
    tool_events = [{"type": "tool_result", "worker_id": "leaf", "delivery": 2, "ts": n} for n in range(3)]
    (tmp_path / "events.jsonl").write_text("\n".join(map(json.dumps, [first, current, *tool_events])), encoding="utf-8")
    assert worker_history(tmp_path, "leaf", limit=2) == [current, tool_events[-1]]


@pytest.mark.parametrize("check_passes, visual_verdict", [
    (True, None), (False, None), (True, "PASS"), (True, "FAIL"),
])
def test_frontend_delivery_hands_verified_candidate_to_integration(tmp_path, check_passes, visual_verdict):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "brief.md").write_text("Deliver a heading.", encoding="utf-8")
    (workspace.root / "verify.py").write_text(
        "from pathlib import Path\n"
        "assert Path('index.html').read_text(encoding='utf-8') == '<h1>Done</h1>'\n",
        encoding="utf-8",
    )
    prepare = runpy.run_path(str(PACKAGE / "prepare_inputs.py"))["prepare"]
    outputs = ["index.html"]
    source = {
        "slices": [{"task": "Implement the HTML", "inputs": ["brief.md"], "outputs": outputs}],
        "acceptance": {"checks": [{"script": "verify.py"}], "baseline_files": ["brief.md"],
                       "timeout_seconds": 60},
    }
    verification_task = "Verify the HTML"
    if visual_verdict is not None:
        visual_review = "visual-review.json"
        (workspace.root / visual_review).write_text('{"scenes":[{"state":"directory_open"}]}', encoding="utf-8")
        source["visual_review"] = visual_review
        verification_task += f" and visually review {visual_review}"
    intake = prepare(workspace.root, source)
    visual_blocks = visual_verdict in ("FAIL",)
    should_publish = check_passes and not visual_blocks
    receipt = {}

    def report(verdict, summary, **data):
        return "report", {"verdict": verdict, "summary": summary, **data}

    def coordinate(messages):
        replies = [message["content"] for message in messages if message["role"] == "tool"]
        if not replies:
            return tool_chunks([("spawn_batch", {"manifest": intake["manifest"], "wait": True})])
        if len(replies) == 1:
            return tool_chunks([("spawn", {"template": "verification", "task": verification_task, "wait": True,
                                           "required_inputs": [*intake["acceptance_inputs"], *outputs]})])
        if len(replies) == 2:
            return tool_chunks([("read_worker_report", {"worker_id": "n003-verification"})])
        if len(replies) == 3:
            verification = json.loads(replies[-1])
            if "check_receipt" not in verification:
                return tool_chunks([report("FAIL", "Verification blocked delivery", artifacts=outputs)])
            receipt.update(verification["check_receipt"])
            # Also probe the host's decision when the coordinator attempts to hand off an incompatible verdict.
            return tool_chunks([("spawn", {"template": "integration", "task": "Write delivery manifest", "wait": True,
                                           "required_check_receipt": {"worker_id": verification["worker_id"],
                                                                      "delivery": receipt["delivery"],
                                                                      "baseline": receipt["baseline"],
                                                                      "candidate_files": outputs},
                                           "required_outputs": ["delivery.json"], "report_required_outputs": True,
                                           "require_output_changes": True})])
        if visual_blocks:
            return tool_chunks([report("FAIL", "Visual review blocked delivery", artifacts=outputs)])
        return tool_chunks([report("PASS", "Published checked candidates", artifacts=[*outputs, "delivery.json"])])

    def integrate(_):
        return tool_chunks([("write_file", {"path": "delivery.json", "content": json.dumps({
            "baseline": receipt["baseline"], "files": receipt["candidate_files"],
        })}), report("PASS", "Wrote the delivery manifest", artifacts=["delivery.json"])])

    def respond(messages):
        template = re.search(r"模板 (\w+)，", messages[0]["content"])[1]
        if template == "lead":
            return coordinate(messages)
        if template == "integration":
            return integrate(messages)
        if template == "verification":
            if check_passes:
                verdict = report(visual_verdict or "PASS", "Checked HTML and resolved the requested review",
                                 include_check_receipt=True)
            else:
                verdict = report("FAIL", "Unexpected heading")
            return tool_chunks([("run_checks", {}), verdict])
        assert template == "implementation"
        heading = "<h1>Done</h1>" if check_passes else "<h1>Wrong</h1>"
        return tool_chunks([("write_file", {"path": "index.html", "content": heading}),
                            report("PASS", "Wrote HTML", artifacts=outputs)])

    provider = FakeProvider(respond)
    tools = build()
    workflow = WorkflowDef.load(PACKAGE / "workflow.json", known_tools=set(tools))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    try:
        result = runtime.start("Deliver and verify the frontend")
        rejected = runtime.log.query(type="spawn_rejected")
        if visual_blocks:
            assert receipt["candidate_files"].keys() == set(outputs)
            assert runtime.workers["n003-verification"].report.verdict == visual_verdict
            assert [(event["template"], event["reason"]) for event in rejected] == [
                ("integration", "check_receipt_unavailable"),
            ]
        else:
            assert not rejected
        assert result.report.verdict == ("PASS" if should_publish else "FAIL")
        manifest = workspace.root / "delivery.json"
        assert manifest.is_file() == should_publish
        if should_publish:
            assert read_json(manifest) == {"baseline": receipt["baseline"], "files": receipt["candidate_files"]}
            assert runtime.workers["n004-integration"].report.artifacts == ["delivery.json"]
        else:
            assert "n004-integration" not in runtime.workers
    finally:
        runtime.log.close()
