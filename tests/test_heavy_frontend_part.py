"""The Heavy frontend part routes only to the selected implementation and review."""
from test_worker_workflow_contracts import _workflow

from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def test_heavy_frontend_part_keeps_its_independent_review():
    heavy = _workflow("heavy")
    part = heavy.select_part("frontend")

    assert heavy.entry == "root"
    assert "frontend_part" in heavy.workers["root"].can_spawn
    assert part.entry == "frontend_part"
    assert part.name == heavy.name and part.version == heavy.version
    assert {"ui_component", "ui_page_lead", "ui_acceptance"} <= part.workers.keys()
    assert "frontend_design" not in part.workers
    lead = part.workers[part.entry]
    assert {"read_image", "write_file", "edit_file"} <= set(lead.tools)
    assert "frontend-design" in lead.skills
    assert not {"root", "architect", "project_slice", "final_verify", "workbench"} & part.workers.keys()
    assert heavy.workers["root"].required_review == "final_verify"
    assert part.workers[part.entry].required_review == "ui_acceptance"
    acceptance = part.workers["ui_acceptance"]
    assert acceptance.require_dispatch_check_scope
    assert not acceptance.can_spawn and acceptance.required_review is None
    assert {"read_image", "page_interact", "window_screenshot", "page_layout", "page_element_screenshot",
            "page_components", "layout_diff", "image_diff"} <= set(acceptance.tools)
    assert "visual-acceptance" in acceptance.skills
    assert not {"write_file", "edit_file"} & set(acceptance.tools)
    assert part.workers[part.entry].require_checks and part.workers["ui_acceptance"].require_checks


def test_heavy_frontend_part_checks_current_ui_and_preserves_server(tmp_path):
    definition = _workflow("heavy").select_part("frontend")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "static").mkdir()
    backend = workspace.root / "server.py"
    original = b"PORT = 8100\n"
    backend.write_bytes(original)
    (workspace.root / "check_build.py").write_text(
        "from pathlib import Path\n"
        "assert Path('server.py').read_bytes() == b'PORT = 8100\\n'\n"
        "assert 'display: grid' in Path('static/layout.css').read_text()\n",
        encoding="utf-8",
    )
    (workspace.root / "check_frontend.py").write_text(
        "from pathlib import Path\n"
        "css = Path('static/layout.css').read_text()\n"
        "assert 'display: grid' in css and 'font-family: serif' not in css, 'Wrong heading style'\n",
        encoding="utf-8",
    )
    (workspace.root / "checks").mkdir()
    (workspace.root / "checks/verify_surface.py").write_text(
        "import sys\nfrom pathlib import Path\nassert sys.argv[1:] == ['layout']\n"
        "assert Path('static/layout.css').is_file()\n", encoding="utf8")
    shared = {"name": "opens", "script": "checks/verify_surface.py", "args": ["layout"]}
    build_check = {"checks": [shared, {"name": "layout", "script": "check_build.py"}]}
    scope = {
        "checks": [shared, {"name": "layout", "script": "check_frontend.py"}],
        "candidate_files": ["static/layout.css"],
        "baseline_files": ["server.py"],
    }
    report = {"verdict": "PASS", "summary": "Checked the selected frontend."}
    visual_failure = {"verdict": "FAIL", "summary": "The heading uses the wrong typeface."}
    observations = {"layout": {"status": "passed", "observation": "The selected stylesheet uses grid"}}
    cases = [{"name": "layout", "setup": "Open the layout", "expected": "Grid, with the approved heading typeface"}]
    cases.append({"name": "opens", "setup": "Select layout", "expected": "Candidate exists"})
    observations["opens"] = {"status": "passed", "observation": "Candidate found"}
    handoff = tool_chunks([("spawn", {"template": "ui_acceptance", "task": "Review the current candidate.",
                                      "check_scope": scope, "acceptance_cases": cases, "wait": True})])
    script = TemplateResponder({
        "frontend_part": [
            tool_chunks([("spawn", {"template": "ui_acceptance", "task": "Review without bound inputs."})]),
            tool_chunks([("spawn", {"template": "project_slice", "task": "Try to launch a backend task.", "wait": True})]),
            tool_chunks([("spawn", {"template": "ui_page_lead", "task": "Read-only inspection",
                                    "check_scope": scope, "required_reads": ["check_frontend.py"]})]),
            tool_chunks([("spawn", {"template": "ui_page_lead", "task": "Update CSS only.", "required_reads": ["check_frontend.py"], "required_outputs": ["static/layout.css"],
                                  "acceptance_cases": cases, "check_scope": {**scope, **build_check}, "wait": True})]),
            tool_chunks([("run_checks", build_check)]),
            tool_chunks([("report", report)]),
            handoff,
            tool_chunks([("run_checks", build_check)]),
            tool_chunks([("report", report)]),
        ],
        "ui_page_lead": [
            tool_chunks([("write_file", {"path": "static/layout.css",
                                         "content": ".page { display: grid; } h1 { font-family: serif; }"})]),
            tool_chunks([("run_checks", {})]),
            handoff,
            tool_chunks([("report", visual_failure)]),
            tool_chunks([("write_file", {"path": "static/layout.css", "content": ".page { display: grid; }"})]),
            tool_chunks([("run_checks", {})]),
            tool_chunks([("send_worker", {"worker_id": "n003-ui_acceptance",
                                          "message": "Recheck the heading from the same failed assertion."}),
                         ("wait_workers", {"worker_ids": ["n003-ui_acceptance"]})]),
            tool_chunks([("report", {**report, "case_results": observations})]),
        ],
        "ui_acceptance": [
            tool_chunks([("run_checks", {})]),
            tool_chunks([("report", {**report, "case_results": observations})]),  # The implementation check passed, the independent UI check failed.
            tool_chunks([("report", visual_failure)]),
            tool_chunks([("run_checks", {})]),
            tool_chunks([("report", {**report, "case_results": observations, "include_check_receipt": True})]),
            tool_chunks([("run_checks", {})]),
            tool_chunks([("report", {**report, "case_results": observations, "include_check_receipt": True})]),
        ],
    })
    runtime = Runtime(definition, FakeProvider(script), tmp_path / "run",
                      workspace=workspace, external_tools=build())
    try:
        root = runtime.start("Improve the layout without changing the service.")
        assert any(row["reason"] == "invalid_check_scope" for row in runtime.log.query(type="spawn_rejected"))
        assert any(row["reason"] == "missing_candidate_output" for row in runtime.log.query(type="spawn_rejected"))
        assert root.status == "done" and root.report.verdict == "PASS", root.report
        assert {worker.template for worker in runtime.workers.values()} == {
            "frontend_part", "ui_page_lead", "ui_acceptance",
        }
        assert backend.read_bytes() == original
        assert [entry["reason"] for entry in runtime.log.query(
            type="report_rejected", worker_id=root.id,
        )] == ["required_review"]
        reviewers = [worker for worker in runtime.workers.values() if worker.template == "ui_acceptance"]
        assert len(reviewers) == 2
        page_reviewer = next(worker for worker in reviewers if worker.parent_id == "n002-ui_page_lead")
        assert page_reviewer.delivery == 2
        assert [event["report"]["verdict"] for event in runtime.log.query(
            type="report", worker_id=page_reviewer.id,
        )] == ["FAIL", "PASS"]
        assert [event["reason"] for event in runtime.log.query(
            type="report_rejected", worker_id=page_reviewer.id,
        )] == ["checks"]
        assert all(worker.report.check_receipt is not None for worker in reviewers)
        assert runtime.workers["n002-ui_page_lead"].delivery == 1
    finally:
        runtime.log.close()


def test_page_can_sign_against_a_frozen_fixture_before_the_service_exists(tmp_path):
    definition = _workflow("heavy").select_part("frontend")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    fixture = workspace.root / "inputs.json"
    fixture.write_text('{"loaded":"ready","empty":"","failed":"not available"}', encoding="utf8")
    (workspace.root / "checks").mkdir()
    check = workspace.root / "checks/verify_surface.py"
    check.write_text(
        "import json\nimport sys\nfrom pathlib import Path\n"
        "assert sys.argv[1:] == ['states']\n"
        "assert not Path('service.py').exists()\n"
        "states = json.loads(Path('inputs.json').read_text())\n"
        "page = Path('page.txt').read_text()\n"
        "assert all(f'{state}:{label}' in page for state, label in states.items())\n",
        encoding="utf8",
    )
    cases = [{"name": "states", "setup": "Render fixed loaded, empty, and failed inputs",
              "expected": "The page renders the corresponding state labels"}]
    scope = {"checks": [{"name": "states", "script": "checks/verify_surface.py", "args": ["states"]}],
             "candidate_files": ["page.txt"], "baseline_files": ["inputs.json"]}
    dispatch = {"template": "ui_page_lead", "task": "Render the page against the fixed inputs.",
                "required_reads": ["inputs.json"], "required_inputs": ["inputs.json"],
                "required_outputs": ["page.txt"], "check_scope": scope, "acceptance_cases": cases, "wait": True}
    report = {"verdict": "PASS", "summary": "Checked the three fixture states on the page.",
              "include_check_receipt": True,
              "case_results": {"states": {"status": "passed", "observation": "All three state labels matched"}}}

    def call(name, args):
        return tool_chunks([(name, args)])

    responders = TemplateResponder({
        "frontend_part": [
            call("spawn", {**dispatch, "required_inputs": ["inputs.json", "service.py"]}),
            call("spawn", dispatch),
            call("spawn", {"template": "ui_acceptance", "task": "Review the local fixture only.",
                           "check_scope": scope, "acceptance_cases": cases, "wait": True}),
            call("run_checks", scope),
            call("report", {"verdict": "PASS", "summary": "The page passed with fixed inputs. Service not covered.",
                            "evidence": ["All three state labels matched"]}),
        ],
        "ui_page_lead": [
            call("write_file", {"path": "page.txt", "content": "loaded:ready\nempty:\nfailed:not available"}),
            call("run_checks", {}),
            call("spawn", {"template": "ui_acceptance", "task": "Independently check the fixture states.", "wait": True}),
            call("report", report),
        ],
        "ui_acceptance": [call("run_checks", {}), call("report", report),
                          call("run_checks", {}), call("report", report)],
    })
    runtime = Runtime(definition, FakeProvider(responders), tmp_path / "run",
                      workspace=workspace, external_tools=build())
    try:
        root = runtime.start("Keep product integration open while verifying the isolated page.")
        page, = (worker for worker in runtime.workers.values() if worker.template == "ui_page_lead")
        reviewer, = (worker for worker in runtime.workers.values() if worker.parent_id == page.id)
        assert page.report.verdict == reviewer.report.verdict == "PASS"
        assert page.report.check_receipt and reviewer.report.check_receipt
        assert root.report.verdict == "PASS"
        rejected, = runtime.log.query(type="spawn_rejected")
        assert rejected["reason"] == "input_unavailable" and rejected["path"] == "service.py"
        assert not (workspace.root / "service.py").exists()
    finally:
        runtime.log.close()
