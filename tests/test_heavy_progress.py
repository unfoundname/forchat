"""Heavy component delivery and assembly at the page owner."""
from test_worker_workflow_contracts import _workflow

from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def test_page_owner_handles_local_components_and_team_owns_shared_components():
    workflow = _workflow("heavy")
    assert not any(worker.command_after_dispatch for worker in workflow.workers.values())
    lead = workflow.workers["ui_page_lead"]
    assert lead.min_children == 0 and lead.require_checks
    assert set(lead.can_spawn) == {"asset_fetcher", "ui_acceptance"}
    assert "ui_component" in workflow.workers["frontend_part"].can_spawn
    assert lead.required_review == "ui_acceptance"
    assert {"spawn_batch", "send_worker", "run_checks", "write_file", "edit_file"} <= set(lead.tools)
    implementer = workflow.workers["project_slice"]
    assert not implementer.can_spawn
    assert implementer.max_rounds is None or implementer.max_rounds > 8


def test_heavy_component_can_deliver_after_eighteen_rounds(tmp_path):
    workflow = _workflow("heavy")
    outputs = {f"section-{i}.css": f".section-{i} {{ order: {i}; }}" for i in range(24)}
    rounds = [tool_chunks([("write_file", {"path": name, "content": content})])
              for name, content in outputs.items()]
    rounds.append(tool_chunks([("report", {"verdict": "PASS", "summary": "All sections written."})]))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = Runtime(workflow, FakeProvider(rounds), tmp_path / "run",
                      external_tools=build(), workspace=RunWorkspace.at(workspace))
    try:
        result = runtime.start("Write the 24 section styles and report.", template="ui_component")
        assert result.status == "done" and result.report.verdict == "PASS"
        assert {file.name: file.read_text(encoding="utf-8") for file in workspace.glob("*.css")} == outputs
    finally:
        runtime.log.close()


def test_small_page_requires_an_independent_review_after_its_own_checks(tmp_path):
    workflow = _workflow("heavy").select_part("frontend")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "theme.css").write_text("main { display: grid; }", encoding="utf-8")
    (workspace.root / "index.html").write_text("<html><head/><body/></html>", encoding="utf-8")
    (workspace.root / "checks").mkdir()
    (workspace.root / "checks/verify_surface.py").write_text(
        "from pathlib import Path\n"
        "from xml.etree import ElementTree\n"
        "page = ElementTree.parse('index.html')\n"
        "assert page.findtext('body/main/h1') == 'Overview'\n"
        "link = page.find(\"head/link[@rel='stylesheet']\")\n"
        "assert Path(link.get('href')).read_text(encoding='utf-8') == 'main { display: grid; }'\n",
        encoding="utf-8",
    )
    page = ('<html><head><link rel="stylesheet" href="theme.css"/></head>'
            '<body><main><h1>Overview</h1></main></body></html>')
    checks = {"checks": [{"name": "check_page.py", "script": "checks/verify_surface.py", "args": ["overview"]}],
              "candidate_files": ["index.html", "theme.css"]}
    report = {"verdict": "PASS", "summary": "Wired the overview to the existing theme."}
    rounds = [
        tool_chunks([("run_checks", checks)]),
        tool_chunks([("report", report)]),
        tool_chunks([("write_file", {"path": "index.html", "content": page})]),
        tool_chunks([("run_checks", checks)]),
        tool_chunks([("report", report)]),
    ]
    rounds.extend([
        tool_chunks([("spawn", {"template": "ui_acceptance", "task": "Check this page.", "wait": True,
                                "check_scope": checks, "acceptance_cases": [{"name": "check_page.py", "setup": "Open overview",
                                "expected": "The heading and linked grid stylesheet are present"}]})]),
        tool_chunks([("report", report)]),
    ])
    responders = TemplateResponder({"ui_page_lead": rounds, "ui_acceptance": [
        tool_chunks([("run_checks", {})]), tool_chunks([("report", {**report, "include_check_receipt": True, "case_results": {"check_page.py": {"status": "passed", "observation": "Overview has the linked grid stylesheet"}}})]),
    ]})
    runtime = Runtime(workflow, FakeProvider(responders), tmp_path / "run", workspace=workspace, external_tools=build())
    try:
        lead = runtime.start("Wire the small overview to its existing theme.", template="ui_page_lead")
        assert lead.report.verdict == "PASS", lead.report
        reviewer, = [w for w in runtime.workers.values() if w.parent_id == lead.id]
        assert reviewer.template == "ui_acceptance" and reviewer.report.check_receipt
        assert [row["passed"] for row in runtime.log.query(type="checks_result", worker_id=lead.id)] == [False, True]
        assert [row["reason"] for row in runtime.log.query(type="report_rejected", worker_id=lead.id)] == ["checks", "required_review"]
        assert (workspace.root / "index.html").read_text(encoding="utf-8") == page
    finally:
        runtime.log.close()
