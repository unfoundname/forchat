"""A complete inspection routes one repair batch through the backend lead."""
import hashlib
import json
from threading import Barrier

from test_required_review import follow, report, spawn
from test_required_review import scoped_review as scoped_review
from test_worker_workflow_contracts import _workflow

from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def test_heavy_batches_review_findings_and_continues_only_affected_owners(tmp_path):
    workflow = _workflow("heavy")
    assert not workflow.workers["final_verify"].self_repair
    assert all(workflow.workers[name].self_repair for name in ("root", "backend_lead", "project_slice"))
    workspace = RunWorkspace.at(tmp_path / "workspace")
    expected = {
        "shortcuts": {"save": "Ctrl+S", "open": "Ctrl+O", "find": "Ctrl+F", "undo": "Ctrl+Z"},
        "routes": {"inbox": "/inbox", "archive": "/archive", "tasks": "/tasks", "home": "/"},
        "exports": {"csv": "text/csv", "txt": "text/plain", "json": "application/json", "png": "image/png"},
    }
    backend = "n002-backend_lead"
    owners = {area: f"n{number:03}-project_slice" for number, area in enumerate(expected, start=3)}
    verifier = "n006-final_verify"
    (workspace.root / "expected.json").write_text(json.dumps(expected), encoding="utf-8")
    (workspace.root / "docs").mkdir()
    (workspace.root / "docs/surface.json").write_text(json.dumps({"items": list(expected)}), encoding="utf-8")
    (workspace.root / "inspect.py").write_text(
        "from pathlib import Path\nimport json, sys\n"
        "area = sys.argv[1]\n"
        "spec = json.loads(Path('expected.json').read_text())[area]\n"
        "actual = json.loads(Path(area + '.json').read_text())\n"
        "defects = [key for key, value in spec.items() if actual.get(key) != value]\n"
        "for key in defects: print(f'ISSUE {area}/{key}')\n"
        "raise SystemExit(bool(defects))\n", encoding="utf-8",
    )
    (workspace.root / "load_mappings.py").write_text(
        "import json\nfrom pathlib import Path\n"
        "for name in json.loads(Path('expected.json').read_text()):\n"
        "    assert isinstance(json.loads(Path(name + '.json').read_text()), dict)\n",
        encoding="utf-8",
    )
    backend_checks = [{"script": "load_mappings.py"}]
    (workspace.root / "check_mapping.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "assert isinstance(json.loads(Path(sys.argv[1]).read_text()), dict)\n", encoding="utf-8")
    scope = {"checks": [{"script": "inspect.py", "args": [area], "name": area} for area in expected],
             "candidate_files": [area + ".json" for area in expected], "baseline_files": ["expected.json"]}
    rendezvous = Barrier(len(owners), timeout=15)
    batches = []

    def call(name, **args):
        return tool_chunks([(name, args)])

    def report(verdict, **args):
        return call("report", verdict=verdict, summary="Completed this delivery.", **args)

    def inspection(messages):
        result = messages[-1]["content"]
        defects = [line.removeprefix("ISSUE ") for line in result.splitlines() if line.startswith("ISSUE ")]
        if defects:
            assert "FAIL" in result
            return report("FAIL", unresolved=defects)
        assert "PASS" in result and "FAIL" not in result
        return report("PASS", include_check_receipt=True)

    def hand_off_findings(messages):
        failed = json.loads(messages[-1]["content"])
        assert failed["verdict"] == "FAIL"
        defects = [item for item in failed["unresolved"] if not item.startswith("阻塞：")]
        batches.append(set(defects))
        return tool_chunks([("send_worker", {"worker_id": backend, "message": "Repair batch: " + json.dumps(defects)}),
                            ("wait_workers", {"worker_ids": [backend]})])

    def dispatch_repairs(messages):
        instructions = [m["content"] for m in messages if m["role"] == "user" and "Repair batch: " in m["content"]]
        defects, _ = json.JSONDecoder().raw_decode(instructions[-1].split("Repair batch: ", 1)[1])
        groups = {}
        for defect in defects:
            area, _ = defect.split("/")
            groups.setdefault(owners[area], []).append(defect)
        dispatch = [("send_worker", {"worker_id": wid, "message": "Repair " + json.dumps(items)})
                    for wid, items in groups.items()]
        return tool_chunks([*dispatch, ("wait_workers", {"worker_ids": list(groups)})])

    def owner_rounds(area):
        path = area + ".json"
        values = {}

        def repair(messages):
            instruction = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            defects, _ = json.JSONDecoder().raw_decode(instruction.split("Repair ", 1)[1])
            first_repair = not values
            for defect in defects:
                section, key = defect.split("/")
                assert section == area
                if defect != "routes/home" or not first_repair:
                    values[key] = expected[area][key]
            return call("write_file", path=path, content=json.dumps(values))

        yield call("write_file", path=path, content="{}")
        yield call("run_checks")
        yield report("PASS")
        # This is the repair delivery. A serial send/wait loop cannot cross this barrier.
        rendezvous.wait()
        yield repair
        yield call("run_checks")
        yield report("PASS")  # One owner's claimed success will fail independent reinspection.
        if area == "routes":
            yield repair
            yield call("run_checks")
            yield report("PASS")

    def backend_rounds():
        yield call("spawn_batch", children=[
            {"template": "project_slice", "task": area, "required_reads": ["expected.json"],
             "paths": [area + ".json", "expected.json", "check_mapping.py"],
             "check_scope": {"checks": [{"script": "check_mapping.py", "args": [area + ".json"]}],
                             "candidate_files": [area + ".json"]}} for area in expected
        ], wait=True)
        yield call("run_checks")
        yield report("PASS")
        for _ in range(2):
            yield dispatch_repairs
            yield call("run_checks")
            yield report("PASS")

    def root_rounds():
        yield call("write_contract", key="behavior", content="Use the published mappings.", covers=list(expected))
        yield call("spawn", template="backend_lead", task="Deliver mappings", check_scope={**scope, "checks": backend_checks}, wait=True)
        yield call("spawn", template="final_verify", task="Inspect", check_scope=scope, wait=True)
        for attempt in range(2):
            yield call("read_worker_report", worker_id=verifier)
            yield hand_off_findings
            yield tool_chunks([("send_worker", {"worker_id": verifier, "message": "Reinspect the merged candidate."}),
                               ("wait_workers", {"worker_ids": [verifier]})])
            if attempt == 0:
                # A passing local smoke cannot overrule the remaining route defect.
                yield call("run_checks", checks=[scope["checks"][0]])
                yield report("PASS")
        yield call("run_checks", **scope)
        yield report("PASS")

    scripts = {area: owner_rounds(area) for area in expected}
    scripts["Deliver mappings"] = backend_rounds()
    scripts["Coordinate"] = root_rounds()
    scripts["Inspect"] = iter([
        call("write_file", path="routes.json", content=json.dumps(expected["routes"])),
        *([call("run_checks"), inspection] * 2),
        call("spawn", template="code_reviewer", task="Review the final repair batch.", wait=True),
        call("run_checks"), inspection,
    ])
    scripts["Review the final repair batch."] = iter([call("read", path="routes.json"), report("PASS")])

    def respond(messages):
        original_task = next(message["content"] for message in messages if message["role"] == "user" and message["content"] in scripts)
        step = next(scripts[original_task])
        return step(messages) if callable(step) else step

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace, external_tools=build())
    try:
        root = runtime.start("Coordinate")
        assert root.report.verdict == "PASS", root.report
        assert batches == [{f"{area}/{key}" for area, keys in expected.items() for key in keys}, {"routes/home"}]
        assert {area: runtime.workers[wid].delivery for area, wid in owners.items()} == {
            "shortcuts": 2, "routes": 3, "exports": 2,
        }
        assert {worker.id for worker in runtime.workers.values() if worker.parent_id == root.id} == {backend, verifier}
        assert set(owners.values()) == {worker.id for worker in runtime.workers.values() if worker.parent_id == backend}
        reviewer, = [worker for worker in runtime.workers.values() if worker.parent_id == verifier]
        assert reviewer.template == "code_reviewer" and reviewer.report.verdict == "PASS"
        assert len(runtime.workers) == 7
        requests = runtime.log.query(type="worker_followup_requested")
        assert {event["sender"] for event in requests if event["worker_id"] in owners.values()} == {backend}
        assert [(event["sender"], event["delivery"]) for event in requests if event["worker_id"] == backend] == [
            (root.id, 2), (root.id, 3)
        ]
        assert {event["sender"] for event in requests if event["worker_id"] == verifier} == {root.id}
        reviews = runtime.log.query(type="report", worker_id=verifier)
        assert [event["report"]["verdict"] for event in reviews] == ["FAIL", "FAIL", "PASS"]
        denied, = runtime.log.query(type="tool_rejected", worker_id=verifier)
        assert (denied["tool"], denied["reason"]) == ("write_file", "not_in_whitelist")
        rejected, = runtime.log.query(type="report_rejected", worker_id=root.id)
        assert rejected["reason"] == "required_review"
        receipt = runtime.workers[verifier].report.check_receipt
        assert receipt["delivery"] == 3
        assert receipt["candidate_files"] == {
            name: hashlib.sha256((workspace.root / name).read_bytes()).hexdigest() for name in scope["candidate_files"]
        }
    finally:
        runtime.log.close()


def test_heavy_acceptance_lead_signs_its_own_current_candidate(tmp_path, scoped_review):
    workspace, raw, tools = scoped_review
    scope = raw["workers"]["reviewer"]["check_scope"]
    (workspace.root / "docs").mkdir()
    (workspace.root / "docs/surface.json").write_text('{"items":["read"]}', encoding="utf-8")
    # The parent can observe a successful smoke while the signed file changes on disk.
    (workspace.root / "parent_smoke.py").write_text(
        "from pathlib import Path\nPath('candidate.txt').write_text('v2')\n", encoding="utf-8",
    )
    signed = tool_chunks([("report", {"verdict": "PASS", "summary": "Independently verified.",
                                      "include_check_receipt": True})])
    check = tool_chunks([("run_checks", {})])
    script = TemplateResponder({
        "root": [
            tool_chunks([("write_contract", {"key": "public", "content": "Read the current candidate.",
                                             "covers": ["read"]})]),
            tool_chunks([("spawn", {"template": "final_verify", "task": "Sign the tested release.",
                                    "check_scope": scope, "wait": True})]),
            tool_chunks([("run_checks", {"checks": [{"script": "parent_smoke.py"}]})]),
            report(), follow("n002-final_verify"), report(),
        ],
        "final_verify": [signed, spawn("code_reviewer"), signed, check, signed,
                         check, signed, follow("n003-code_reviewer"), signed],
        "code_reviewer": [tool_chunks([("read", {"path": "candidate.txt"})]), report()] * 2,
    })
    runtime = Runtime(_workflow("heavy"), FakeProvider(script), tmp_path / "run",
                      workspace=workspace, external_tools=tools)
    try:
        root = runtime.start("Only release a candidate that acceptance independently checked.")
        assert root.report.verdict == "PASS", root.report
        verifier = runtime.workers["n002-final_verify"]
        helper = runtime.workers["n003-code_reviewer"]
        assert helper.parent_id == verifier.id and helper.report.verdict == "PASS"
        rejected = runtime.log.query(type="report_rejected", worker_id=verifier.id)
        assert [entry["reason"] for entry in rejected] == ["required_review", "checks", "required_review"]
        assert "请派发直接子 worker code_reviewer" in rejected[0]["error"]
        assert "早于本轮" in rejected[2]["error"] and helper.delivery == 2
        stale, = runtime.log.query(type="report_rejected", worker_id=root.id)
        assert stale["reason"] == "required_review" and "验收回执已失效" in stale["error"]
        assert verifier.delivery == 2 and verifier.report.check_receipt["delivery"] == 2
        receipts = [row["report"]["check_receipt"] for row in runtime.log.query(type="report", worker_id=verifier.id)]
        assert [receipt["candidate_files"]["candidate.txt"] for receipt in receipts] == [
            hashlib.sha256(value).hexdigest() for value in (b"v1", b"v2")
        ]
    finally:
        runtime.log.close()
