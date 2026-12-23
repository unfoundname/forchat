"""Heavy routes a full-stack delivery through coordinators and signs the assembled product."""
import json
from threading import Barrier

from test_worker_workflow_contracts import _workflow

from forchat.primitives import EventLog, Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.workflow_parts import part_workers


def test_heavy_dispatch_schema_offers_only_supported_case_plans(tmp_path):
    workflow = _workflow("heavy")
    runtime = Runtime(workflow, FakeProvider([]), tmp_path / "run", external_tools=build())
    try:
        for lead_name in ("frontend_recheck", "backend_lead", "root", "delivery_lead"):
            specs = {entry["function"]["name"]: entry["function"]["parameters"]
                     for entry in runtime._tool_specs(workflow.workers[lead_name])}
            assert not {"spawn", "spawn_batch"}.intersection(specs)
            properties = specs["dispatch"]["properties"]["children"]["items"]["properties"]
            assert "check_scope" in properties
            if lead_name == "root":
                assert "acceptance_cases" in properties
                scoped = properties["check_scope"]["description"]
                assert "派 final_verify 时必填" in scoped and "frontend_part" not in scoped and "backend_lead" not in scoped
                assert set(properties["template"]["enum"]) == {"frontend_part", "backend_lead", "final_verify"}
            elif lead_name == "delivery_lead":
                assert "派 final_verify 时必填" in properties["check_scope"]["description"]
            else:
                assert "acceptance_cases" not in properties
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_heavy_control_capabilities_are_reachable() -> None:
    workflow = _workflow("heavy")
    root = workflow.workers[workflow.entry]
    engineering = {"environment", "integrator", "workbench", "final_verify", "code_reviewer"}
    assert set(root.can_spawn) == {"frontend_part", "backend_lead", "final_verify"}
    assert not any("spawn" in hook for hooks in root.hooks.values() for hook in hooks)
    frontend = workflow.select_part("frontend")
    assert {"ui_page_lead", "ui_component", "ui_acceptance"} <= frontend.workers.keys()
    assert set(part_workers(workflow.workers, workflow.entry)) == set(workflow.workers) - {
        "installed_verify", "delivery_lead", "workbench", "environment", "integrator",
    }
    assert "project_slice" in workflow.workers["backend_lead"].can_spawn
    delivery = workflow.select_part("delivery")
    assert delivery.entry == "delivery_lead" and set(delivery.workers[delivery.entry].can_spawn) == engineering
    environment = workflow.workers["environment"]
    assert environment.one_per_parent and environment.implementation_worktree and not environment.can_spawn
    assert {w.name for w in workflow.workers.values() if environment.name in w.can_spawn} == {"delivery_lead"}
    assert ("pnpm", "install", "--frozen-lockfile") in {command.argv for command in environment.command_scope}
    assert not {"architect", "frontend_design"} & workflow.workers.keys()
    assert "asset_fetcher" not in workflow.workers["backend_lead"].can_spawn
    assert {"write_contract", "write_artifact", "read_image", "bash"} <= set(root.tools)
    assert not {"write_file", "edit_file"} & set(root.tools)
    assert not {"area_lead", "skill_scout", "recon", "spike", "ui_planner", "ui_refs", "code_grapher",
                "layout_inspector", "ui_page_assembler", "server_validator"} & workflow.workers.keys()
    assert {"git", "spawn_batch", "send_worker", "run_checks"} <= set(root.tools)
    assert root.require_coverage and not root.require_checks
    assert all(workflow.workers[name].require_dispatch_check_scope for name in
               ("project_slice", "ui_page_lead", "final_verify", "ui_acceptance"))
    assert not any(workflow.workers[name].require_dispatch_check_scope for name in ("frontend_part", "backend_lead"))
    verifier = workflow.workers["final_verify"]
    assert verifier.require_checks and verifier.require_delegated_pass and verifier.one_per_parent
    assert workflow.workers["delivery_lead"].required_review == verifier.name
    assert root.required_review == verifier.name
    assert all(workflow.workers[name].require_delegated_pass for name in (
        "root", "frontend_part", "ui_page_lead", "backend_lead", "delivery_lead", "frontend_recheck"))
    assert workflow.workers["frontend_recheck"].required_review == "candidate_review"
    assert "propose_contract_change" in workflow.workers["frontend_part"].tools
    assert verifier.required_review == "code_reviewer"
    assert {w.name for w in workflow.workers.values() if "code_reviewer" in w.can_spawn} == {
        verifier.name, "delivery_lead",
    }
    assert {"run_checks", "read_worker_report", "read_image", "page_interact"} <= set(verifier.tools)
    assert not {"write_file", "edit_file", "bash"} & set(verifier.tools)
    assert "bash" in workflow.workers["workbench"].tools
    integrator = workflow.workers["integrator"]
    assert {"git", "edit_file", "read_worker_report", "read_contracts",
            "verify_contract", "run_checks", "report"} <= set(integrator.tools)
    assert integrator.require_checks


def test_heavy_backend_lead_can_finish_one_fix_without_forwarding_it(tmp_path):
    workflow = _workflow("heavy")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "limit.py").write_text("PAGE_LIMIT = 0\n", encoding="utf-8")
    (workspace.root / "check_limit.py").write_text(
        "from pathlib import Path\nassert Path('limit.py').read_text().strip() == 'PAGE_LIMIT = 25'\n",
        encoding="utf-8",
    )
    scope = {"checks": [{"script": "check_limit.py"}], "candidate_files": ["limit.py"]}
    script = [
        tool_chunks([("run_checks", scope)]),
        tool_chunks([("write_file", {"path": "limit.py", "content": "PAGE_LIMIT = 25\n"})]),
        tool_chunks([("run_checks", scope)]),
        tool_chunks([("report", {"summary": "Fixed and checked the pagination limit.", "verdict": "PASS"})]),
    ]
    runtime = Runtime(workflow, FakeProvider(script), tmp_path / "run", workspace=workspace, external_tools=build())
    try:
        lead = runtime.start("Fix the pagination limit.", template="backend_lead")
        assert lead.report.verdict == "PASS", lead.report
        assert list(runtime.workers) == [lead.id]
        assert [check["passed"] for check in runtime.log.query(type="checks_result")] == [False, True]
    finally:
        runtime.log.close()


def test_heavy_root_approves_an_api_change_and_both_leads_deliver_the_same_version(tmp_path):
    workflow = _workflow("heavy")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    base = workspace.root
    feature, key = "list-notes", "notes-api"
    initial = {"endpoint": "GET /api/notes", "fields": ["items"]}
    current = {**initial, "fields": ["items", "next_cursor"]}
    for name in ("client", "service"):
        (base / f"{name}.json").write_text(json.dumps(initial), encoding="utf-8")
    (base / "docs").mkdir()
    (base / "docs/surface.json").write_text(json.dumps({"items": [{"id": feature}]}), encoding="utf-8")
    (base / "checks").mkdir()
    (base / "checks/verify_surface.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "api = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
        "assert api['endpoint'] == 'GET /api/notes' and 'items' in api['fields']\n",
        encoding="utf-8",
    )
    (base / "checks/integration.py").write_text(
        "from pathlib import Path\nimport json\n"
        "client, service = [json.loads(Path(name).read_text(encoding='utf-8')) "
        "for name in ('client.json', 'service.json')]\n"
        f"assert client == service == {current!r}\n",
        encoding="utf-8",
    )
    front_check = [{"name": feature, "script": "checks/verify_surface.py", "args": ["client.json"]}]
    back_check = [{"script": "checks/verify_surface.py", "args": ["service.json"]}]
    front_scope = {"checks": front_check, "candidate_files": ["client.json"]}
    back_scope = {"checks": back_check, "candidate_files": ["service.json"]}
    final_scope = {"checks": [{"script": "checks/integration.py"}],
                   "candidate_files": ["client.json", "service.json"]}
    states = [{"name": feature, "setup": "Read the list response", "expected": "The client can use the notes list."}]
    observations = {feature: {"status": "passed", "observation": "The configured notes response is readable."}}
    frontend, backend, page_review = "n002-frontend_part", "n003-backend_lead", "n004-ui_acceptance"
    request = "notes-api v1 has no next_cursor; my proposed v2 retains items and adds next_cursor."
    handoff = "Use the approved notes-api v2 for list-notes. GET /api/notes retains items and adds next_cursor."

    def call(tool, **args):
        return tool_chunks([(tool, args)])

    def read():
        return call("read_contracts", key=key)

    def send(worker_id, message, **args):
        return call("send_worker", worker_id=worker_id, message=message, **args)

    def report(version, **args):
        return call("report", verdict="PASS", summary=f"Verified {key} v{version}.",
                    contracts_used={key: version}, **args)

    change = {"key": key, "content": json.dumps(current), "reason": request,
              "affected": [frontend, backend], "covers": [feature]}
    script = TemplateResponder({
        "root": [
            call("write_contract", key=key, content=json.dumps(initial), status="frozen", covers=[feature]),
            call("spawn_batch", wait=True, children=[
                {"template": "frontend_part", "task": "Implement list-notes with notes-api v1.",
                 "check_scope": front_scope, "acceptance_cases": states},
                {"template": "backend_lead", "task": "Provide list-notes with notes-api v1.",
                 "check_scope": back_scope},
            ]),
            call("wait_workers", worker_ids=[frontend, backend]),
            read(),
            call("decide_contract_change", change_id="cc-1", approve=True, note=handoff),
            send(frontend, handoff, after_delivery=1),
            send(backend, handoff, after_delivery=1),
            call("wait_workers", worker_ids=[frontend, backend]),
            call("read_worker_report", worker_id=frontend),
            call("read_worker_report", worker_id=backend),
            call("spawn", template="final_verify", task="Verify list-notes using notes-api v2.",
                 wait=True, check_scope=final_scope),
            report(2),
        ],
        "frontend_part": [
            read(),
            call("spawn", template="ui_acceptance", task="Check notes-api v1 consumer.", wait=True),
            call("run_checks"),
            report(1, case_results=observations, include_check_receipt=True),
            read(),
            call("write_file", path="client.json", content=json.dumps(current)),
            send(page_review, handoff, after_delivery=1),
            call("wait_workers", worker_ids=[page_review]),
            call("run_checks"),
            report(2, case_results=observations, include_check_receipt=True),
        ],
        "backend_lead": [
            read(),
            call("write_contract", key=key, content=json.dumps(current), replace=True),
            call("propose_contract_change", **change),
            send("n001-root", "Review cc-1. " + request),
            call("run_checks"),
            report(1, include_check_receipt=True),
            report(1),
            read(),
            call("write_file", path="service.json", content=json.dumps(current)),
            call("run_checks"),
            report(2, include_check_receipt=True),
        ],
        "ui_acceptance": [
            read(), call("run_checks"), report(1, case_results=observations, include_check_receipt=True),
            read(), call("run_checks"), report(2, case_results=observations, include_check_receipt=True),
        ],
        "final_verify": [
            call("spawn", template="code_reviewer", task="Review the two compatible notes API consumers.", wait=True),
            call("run_checks"), report(2, include_check_receipt=True),
        ],
        "code_reviewer": [call("read", path="client.json"), call("read", path="service.json"), report(2)],
    })
    run_dir = tmp_path / "run"
    runtime = Runtime(workflow, FakeProvider(script), run_dir, workspace=workspace, external_tools=build())
    try:
        root = runtime.start("Deliver the notes list and coordinate changes to the shared response.")
        assert root.report.verdict == "PASS", root.report
        decided, = runtime.log.query(type="contract_change_decided")
        assert (decided["worker_id"], decided["change_id"], decided["approved"]) == (root.id, "cc-1", True)
        writes = runtime.log.query(type="contract_written")
        assert [(event["worker_id"], event["version"]) for event in writes] == [(root.id, 1), (root.id, 2)]
        denied, = runtime.log.query(type="tool_rejected", worker_id=backend)
        assert (denied["tool"], denied["reason"]) == ("write_contract", "not_in_whitelist")
        stale, = runtime.log.query(type="contract_version_mismatch", worker_id=backend)
        assert (stale["declared"], stale["current"]) == (1, 2)
        assert any(event["sender"] == backend and event["text"].startswith("Review cc-1")
                   for event in runtime.log.query(type="worker_message", worker_id=root.id))
        for worker_id, file, scope in ((frontend, "client.json", front_scope), (backend, "service.json", back_scope)):
            reads = [event["result"] for event in runtime.log.query(type="tool_result", worker_id=worker_id)
                     if event["tool"] == "read_contracts"]
            assert len(reads) == 2 and f"{key} v1 [frozen]" in reads[0]
            assert f"{key} v2 [frozen]" in reads[1] and "next_cursor" in reads[1]
            reports = runtime.log.query(type="report", worker_id=worker_id)
            assert [event["report"]["contracts_used"] for event in reports] == [{key: 1}, {key: 2}]
            worker = runtime.workers[worker_id]
            assert worker.delivery == 2 and worker.last_instruction == handoff
            assert worker.report.check_receipt["checks"] == scope["checks"]
            assert json.loads((base / file).read_text(encoding="utf-8")) == current
        verifier, = [worker for worker in runtime.workers.values() if worker.template == "final_verify"]
        assert verifier.parent_id == root.id
        assert verifier.report.contracts_used == {key: 2}
        assert verifier.report.check_receipt["checks"] == final_scope["checks"]
    finally:
        runtime.scheduler.shutdown()
        runtime.log.close()


def test_heavy_full_delivery_shares_planning_and_parallelizes_implementation(tmp_path, monkeypatch):
    from forchat.primitives import unscoped_checks

    # Real dependency trees can exceed the snapshot limit. Final acceptance must
    # still verify the declared candidates without certifying the entire directory.
    monkeypatch.setattr(unscoped_checks, "_MAX_ENTRIES", 0)
    workflow = _workflow("heavy")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "brief.txt").write_text(
        "Expose four sections with the same layout and list them via /api/sections.", encoding="utf-8",
    )
    sections = ["overview", "content", "history", "settings"]
    (workspace.root / "docs").mkdir()
    (workspace.root / "docs/surface.json").write_text(json.dumps({"items": sections}), encoding="utf-8")
    outputs = [name + extension for name in sections for extension in (".css", ".html")]
    rule = ".page { display: grid; }"
    page = "\n".join(f'<iframe title="{name}" src="{name}.html"></iframe>' for name in sections)
    (workspace.root / "navigation.py").write_text(f"SECTIONS = {sections!r}\n", encoding="utf-8")
    (workspace.root / "probe.py").write_text(
        "from navigation import SECTIONS\nassert len(set(SECTIONS)) == 4\n", encoding="utf-8",
    )
    (workspace.root / "check.py").write_text(
        "from pathlib import Path\nfrom navigation import SECTIONS\n"
        "index = Path('index.html').read_text()\n"
        "for name in SECTIONS:\n"
        "    assert f'src=\"{name}.html\"' in index\n"
        "    assert f'href=\"{name}.css\"' in Path(name + '.html').read_text()\n"
        f"    assert Path(name + '.css').read_text() == {rule!r}\n",
        encoding="utf-8",
    )
    service = """from pathlib import Path
from navigation import SECTIONS
from catalog import section_payload

def application(env, respond):
    if env["PATH_INFO"] == "/api/sections":
        respond("200 OK", [("Content-Type", "application/json")])
        return [section_payload()]
    pages = {"index.html": "text/html"}
    for name in SECTIONS:
        pages[name + ".html"] = "text/html"
        pages[name + ".css"] = "text/css"
    path = env["PATH_INFO"].removeprefix("/") or "index.html"
    if path in pages:
        respond("200 OK", [("Content-Type", pages[path])])
        return [Path(path).read_bytes()]
    respond("404 Not Found", [])
    return []
"""
    backend_outputs = {
        "service.py": service,
        "catalog.py": "import json\nfrom navigation import SECTIONS\n\n"
                      "def section_payload():\n    return json.dumps(SECTIONS).encode()\n",
    }
    (workspace.root / "check_service.py").write_text(
        "from service import application\nfrom navigation import SECTIONS\nimport json\n"
        "status = []\nbody = application({'PATH_INFO': '/api/sections'}, lambda code, _: status.append(code))\n"
        "assert status == ['200 OK'] and json.loads(body[0]) == SECTIONS\n",
        encoding="utf-8",
    )
    (workspace.root / "check_http.py").write_text(
        """from http.client import HTTPConnection
from threading import Thread
from wsgiref.simple_server import make_server
import json
from service import application

with make_server("127.0.0.1", 0, application) as server:
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request("GET", "/api/sections")
        response = connection.getresponse()
        assert response.status == 200 and response.getheader("Content-Type") == "application/json"
        sections = json.loads(response.read())
        assert sections == ["overview", "content", "history", "settings"]
        connection.request("GET", "/")
        response = connection.getresponse()
        assert response.status == 200
        page = response.read().decode()
        assert all(f'src="{name}.html"' in page for name in sections)
        connection.request("GET", "/overview.html")
        response = connection.getresponse()
        assert response.status == 200 and 'href="overview.css"' in response.read().decode()
        connection.request("GET", "/overview.css")
        response = connection.getresponse()
        assert response.status == 200 and b"display: grid" in response.read()
    finally:
        connection.close()
        server.shutdown()
        thread.join()
""", encoding="utf-8")
    (workspace.root / "checks").mkdir(exist_ok=True)
    (workspace.root / "checks/verify_surface.py").write_text(
        "import runpy, sys\nassert sys.argv[1:] == ['sections']\nsys.path.insert(0, '.')\nrunpy.run_path('check.py')\n",
        encoding="utf8")
    ui_scope = {"checks": [{"name": "check.py", "script": "checks/verify_surface.py", "args": ["sections"]}], "candidate_files": [*outputs, "index.html"],
                "baseline_files": ["brief.txt", "navigation.py", "check.py"]}
    backend_scope = {"checks": [{"script": "check_service.py"}], "candidate_files": list(backend_outputs),
                     "baseline_files": ["navigation.py"]}
    (workspace.root / "check_module.py").write_text(
        "import ast, sys\nfrom pathlib import Path\nast.parse(Path(sys.argv[1]).read_text())\n", encoding="utf-8")
    final_scope = {**ui_scope, "checks": [{"script": "check_http.py"}],
                   "candidate_files": [*ui_scope["candidate_files"], *backend_outputs]}

    def call(tool, **args):
        return tool_chunks([(tool, args)])

    states = [{"name": "check.py", "setup": "Open the integrated sections",
               "expected": "All four sections appear in navigation order"}]

    def spawn(template, **args):
        if template in {"ui_page_lead", "ui_acceptance"}:
            args["acceptance_cases"] = states
        return call("spawn", template=template, task=f"Deliver {template}.", wait=True, **args)

    def report(**args):
        return call("report", summary="Delivered this assignment.", verdict="PASS", **args)

    observed = {"check.py": {"status": "passed", "observation": "Four sections matched the expected order"}}
    script = TemplateResponder({
        "root": [
            spawn("delivery_lead"),
            call("read", path="brief.txt"),
            call("run_checks", checks=[{"script": "probe.py"}]),
            call("write_file", path="root_source.py", content="bypassed = True\n"),
            call("write_contract", key="sections", status="frozen", covers=sections,
                 content="GET /api/sections returns 200 application/json with the four section IDs in navigation order."),
            call("spawn_batch", children=[
                {"template": "backend_lead", "task": "Deliver the service.", "check_scope": backend_scope},
                {"template": "frontend_part", "task": "Deliver the interface.", "check_scope": ui_scope, "acceptance_cases": states},
            ], wait=True),
            spawn("final_verify", check_scope=final_scope),
            call("run_checks", **final_scope),
            report(),
        ],
        "frontend_part": [
            call("read", path="brief.txt"), call("write_file", path="design.css", content=rule),
            call("spawn_batch", children=[
                {"template": "ui_component", "task": name, "required_inputs": ["design.css"],
                 "required_outputs": [name + ".css", name + ".html"]} for name in sections
            ], wait=True),
            spawn("ui_page_lead", check_scope=ui_scope, required_reads=["brief.txt"], required_outputs=["index.html"]),
            spawn("ui_acceptance", check_scope=ui_scope),
            call("run_checks", **ui_scope),
            report(case_results=observed),
        ],
        "backend_lead": [
            call("spawn_batch", children=[{"template": "project_slice", "task": name,
                                          "required_reads": ["brief.txt"], "required_outputs": [name],
                                          "check_scope": {"candidate_files": [name], "checks": [
                                              {"script": "check_module.py", "args": [name]}]}}
                                         for name in backend_outputs], wait=True),
            call("run_checks"),
            report(artifacts=list(backend_outputs), include_check_receipt=True),
        ],
        "ui_page_lead": [
            call("write_file", path="index.html", content=page),
            call("run_checks", **ui_scope),
            spawn("ui_acceptance", check_scope=ui_scope),
            report(case_results=observed),
        ],
        "ui_acceptance": [call("run_checks"), report(include_check_receipt=True, case_results=observed)] * 2,
        "final_verify": [spawn("code_reviewer"), call("run_checks"), report(include_check_receipt=True)],
        "code_reviewer": [call("read", path="service.py"), call("read", path="index.html"), report()],
    })
    all_slices_started = Barrier(len(sections) + len(backend_outputs), timeout=15)

    def respond(messages):
        task = next((m["content"] for m in messages if m["role"] == "user" and (m["content"] in sections or m["content"] in backend_outputs)), None)
        if task not in sections and task not in backend_outputs:
            return script(messages)
        results = [message["content"] for message in messages if message["role"] == "tool"]
        if not results:
            all_slices_started.wait()
            if task in backend_outputs:
                return call("write_file", path=task, content=backend_outputs[task])
            return call("read", path="design.css")
        if task in backend_outputs:
            if len(results) == 1:
                return call("run_checks")
            return report(artifacts=[task])
        if len(results) == 1:
            assert rule in results[0]
            return call("write_file", path=task + ".css", content=rule)
        if len(results) == 2:
            return call("write_file", path=task + ".html", content=f'<link rel="stylesheet" href="{task}.css">')
        return report()

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run",
                      workspace=workspace, external_tools=build())
    try:
        root = runtime.start("Build the four sections from the shared brief.")
        assert root.report.verdict == "PASS", root.report
        assert not any(e.get("reason") == "receipt_unavailable" for e in runtime.log.query(type="checks_result"))
        rejected, = runtime.log.query(type="spawn_rejected")
        assert (rejected["worker_id"], rejected["reason"], rejected["template"]) == (root.id, "not_allowed", "delivery_lead")
        denied, = runtime.log.query(type="tool_rejected", worker_id=root.id)
        assert (denied["tool"], denied["reason"]) == ("write_file", "not_in_whitelist")
        assert not (workspace.root / "root_source.py").exists()
        assert not runtime.log.query(type="report_rejected")
        assert runtime.scheduler.stats()["peak_running"] >= all_slices_started.parties
        workers = list(runtime.workers.values())
        team, = [worker for worker in workers if worker.template == "frontend_part"]
        assert {w.template for w in workers if w.parent_id == root.id} == {
            "final_verify", "backend_lead", "frontend_part",
        }
        assert not any(w.template == "architect" for w in workers)
        contract = runtime.state["contracts"]["sections"]
        assert contract["owner"] == root.id and contract["status"] == "frozen"
        backend, = [w for w in workers if w.template == "backend_lead"]
        assert set(backend_outputs) <= set(backend.report.artifacts)
        assert backend.report.check_receipt["checks"] == backend_scope["checks"]
        assert {w.task for w in workers if w.parent_id == backend.id and w.template == "project_slice"} == set(backend_outputs)
        assert [r["passed"] for r in runtime.log.query(type="checks_result", worker_id=root.id)] == [True, True]
        assert not any(w.template == "frontend_design" for w in workers)
        design, = [e for e in runtime.log.query(type="tool_call", worker_id=team.id) if e["tool"] == "write_file"]
        assert "design.css" in str(design["arguments"])
        page_owner, = [w for w in workers if w.template == "ui_page_lead"]
        assert page_owner.parent_id == team.id
        assert {w.task for w in workers if w.parent_id == team.id and w.template == "ui_component"} == set(sections)
        assert (workspace.root / "index.html").read_text(encoding="utf-8") == page
        ui_reviewers = [w for w in workers if w.template == "ui_acceptance"]
        assert {w.parent_id for w in ui_reviewers} == {page_owner.id, team.id}
        assert all(w.report.check_receipt["checks"] == ui_scope["checks"] for w in ui_reviewers)
        verifier, = [w for w in workers if w.template == "final_verify"]
        reviewer, = [w for w in workers if w.template == "code_reviewer"]
        assert verifier.parent_id == root.id and verifier.report.verdict == "PASS"
        assert reviewer.parent_id == verifier.id and reviewer.report.verdict == "PASS"
        reads = [entry["arguments"]["path"] for entry in EventLog.iter_existing(tmp_path / "run", stream="tools")
                 if entry["type"] == "tool_call" and entry["worker_id"] == reviewer.id and entry["tool"] == "read"]
        assert reads == ["service.py", "index.html"]
        assert verifier.report.check_receipt["checks"] == final_scope["checks"]
        assert set(verifier.report.check_receipt["candidate_files"]) == set(final_scope["candidate_files"])
    finally:
        runtime.log.close()
