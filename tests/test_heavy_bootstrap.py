"""Full Heavy can start both domain coordinators before their local checks exist."""
import json
from threading import Barrier

from test_worker_workflow_contracts import _workflow

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def test_heavy_leads_launch_from_frozen_contract_then_bind_own_scopes(tmp_path):
    definition = _workflow("heavy")
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    (project / "docs").mkdir()
    (project / "docs/surface.json").write_text('{"items":["request","response"]}', encoding="utf-8")
    initialize_snapshot_repository(project)
    factory = GitWorktreeFactory(project, project / ".worktrees")
    base = factory.revision(project)
    started = Barrier(2, timeout=30)
    checks = {
        "frontend_part": {"name": "front-fixture", "script": "checks/verify_surface.py", "args": ["frontend"]},
        "backend_lead": {"name": "back-fixture", "script": "checks/check_service.py"},
    }
    layer = {"frontend_part": "frontend", "backend_lead": "backend"}

    def call(name, **args):
        return tool_chunks([(name, args)])

    def sign(*, case=None, evidence=False):
        result = {"verdict": "PASS", "summary": "The frozen check passed."}
        if case:
            result["case_results"] = {case: {"status": "passed", "observation": "The candidate matched its fixture."}}
        if evidence:
            result["include_check_receipt"] = True
        return call("report", **result)

    def remember_both_leads(_messages):
        assert not (project / "checks").exists()
        started.wait()
        return call("read_contracts", key="request-response")

    def deliberate_leaf_probe(messages):
        assert "text:" in messages[-1]["content"]
        kind = "ui_page_lead" if "模板 frontend_part" in messages[0]["content"] else "project_slice"
        return call("spawn", template=kind, task="A prematurely requested leaf without scope", wait=True)

    def merge_report(messages):
        report = json.loads(messages[-1]["content"])
        assert report["verdict"] == "PASS" and report["check_receipt"]
        return call("git", args=["merge", "--no-edit", report["source_commit"]])

    def read_lead(template):
        def read(_messages):
            lead, = [worker for worker in runtime.workers.values() if worker.template == template]
            return call("read_worker_report", worker_id=lead.id)
        return read

    def lead_steps(template):
        kind = layer[template]
        fixture = f"fixtures/{kind}.txt"
        candidate = f"{kind}.txt"
        check = checks[template]
        scope = {"checks": [check], "baseline_files": [fixture], "candidate_files": [candidate]}
        state = {"name": check["name"], "setup": "Read the frozen layer fixture", "expected": "Matches the candidate"}
        script = ("from pathlib import Path\n"
                  f"assert Path({fixture!r}).read_bytes() == Path({candidate!r}).read_bytes()\n")
        seed_files = [check["script"], fixture]
        authored_design = []
        if kind == "frontend":
            seed_files.append("docs/design.md")
            authored_design = [call("write_file", path="docs/design.md", content="One editable field and one submit button.\n")]
        binder = call("run_checks", check_scope=scope, acceptance_cases=[state])
        steps = [remember_both_leads, deliberate_leaf_probe,
                 call("write_file", path=check["script"], content=script),
                 call("write_file", path=fixture, content="ready\n"), *authored_design,
                 binder,  # The uncommitted check cannot become a frozen scope.
                 call("git", args=["add", "--", *seed_files]),
                 call("git", args=["commit", "-m", f"Prepare {kind} checks"]), binder,
                 call("write_file", path=candidate, content="ready\n"),
                 call("git", args=["add", "--", candidate]),
                 call("git", args=["commit", "-m", f"Deliver {kind}"]), call("run_checks")]
        if kind == "frontend":
            steps.append(call("spawn", template="ui_acceptance", task="Check frontend against the scoped fixture", wait=True))
        return [*steps, sign(case=check["name"], evidence=True)]

    scope = {"checks": list(checks.values()), "candidate_files": [f"{kind}.txt" for kind in layer.values()],
             "baseline_files": [f"fixtures/{kind}.txt" for kind in layer.values()]}
    script = TemplateResponder({
        "root": [call("write_contract", key="request-response", status="frozen", covers=["request", "response"],
                      content="text: request and response contain one UTF-8 string."),
                 call("spawn_batch", children=[{"template": template, "task": f"Lead {kind} from request-response v1"}
                                              for template, kind in layer.items()], wait=False),
                 call("wait_workers"), read_lead("frontend_part"), merge_report, read_lead("backend_lead"), merge_report,
                 call("spawn", template="final_verify", task="Verify both merged domain candidates", check_scope=scope, wait=True),
                 sign()],
        "frontend_part": lead_steps("frontend_part"),
        "backend_lead": lead_steps("backend_lead"),
        "ui_acceptance": [call("run_checks"), sign(case="front-fixture", evidence=True)],
        "final_verify": [call("spawn", template="code_reviewer", task="Read the merged sources", wait=True),
                         call("run_checks"), sign(evidence=True)],
        "code_reviewer": [call("read", path="frontend.txt"), call("read", path="backend.txt"), sign()],
    })

    def respond(messages):
        current = script(messages)
        return current(messages) if callable(current) else current

    runtime = Runtime(definition, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      worktree_factory=factory, external_tools=build(), guard=Policy(project).check)
    try:
        root = runtime.start("Start the domain leads before any local check or fixture exists.")
        assert root.report.verdict == "PASS", root.report
        events = list(runtime.log.iter_events())
        leads = {worker.template: worker for worker in runtime.workers.values() if worker.template in layer}
        assert set(leads) == set(layer)
        assert set(worker.template for worker in runtime.workers.values() if worker.parent_id == root.id) == {
            "frontend_part", "backend_lead", "final_verify",
        }
        frozen, = runtime.log.query(type="contract_written")
        assert frozen["status"] == "frozen"
        for template, lead in leads.items():
            created, = [event for event in events if event["type"] == "worker_created" and event["worker_id"] == lead.id]
            assert "check_scope" not in created and created["dispatch_preflight"]["slice_base"] == base
            bound, = runtime.log.query(type="integration_checks_assigned", worker_id=lead.id)
            assert frozen["ts"] < created["ts"] < bound["ts"] and bound["reason"] == "slice_bootstrap"
            assert bound["scope"]["candidate_files"] == [
                f'{lead.dispatch_preflight["slice_checkout"]}/{layer[template]}.txt',
            ]
            binding_replies = [event["result"] for event in runtime.log.query(type="tool_result", worker_id=lead.id)
                               if event["tool"] == "run_checks"]
            assert len(binding_replies) == 3 and "先提交检查脚本和基准" in binding_replies[0]
            assert "已冻结本切片的验收范围" in binding_replies[1] and "先完成候选" in binding_replies[1]
            local, = runtime.log.query(type="checks_result", worker_id=lead.id)
            assert local["scoped"] and local["passed"]
            assert local["check_names"] == [checks[template]["name"]]
            assert lead.report.check_receipt and factory.integrated(lead.report.source_commit)
        assert not runtime.log.query(type="tool_error")
        denied = runtime.log.query(type="spawn_rejected")
        assert {(event["template"], event["reason"]) for event in denied} == {
            ("ui_page_lead", "invalid_check_scope"), ("project_slice", "invalid_check_scope"),
        }
        assert (project / "docs/design.md").is_file()
        verifier, = [worker for worker in runtime.workers.values() if worker.template == "final_verify"]
        final, = runtime.log.query(type="checks_result", worker_id=verifier.id)
        assert final["check_names"] == ["front-fixture", "back-fixture"] and final["passed"]
    finally:
        runtime.log.close()
