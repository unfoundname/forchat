"""Exercise the frozen asset oracle and the scoped transport without a model."""
import hashlib
import json
import runpy
import shutil
from pathlib import Path

from examples.fixture_navigation import serve_routes
from forchat.checks import run_python_checks
from forchat.isolation import workspace_scope
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/asset-delivery"
CASE = runpy.run_path(str(EXAMPLE / "run_case.py"))


def test_asset_delivery_rejects_unknown_request_and_wrong_file(tmp_path):
    case = tmp_path / "inputs/case"
    payload = CASE["png"]((30, 120, 150))
    routes = {f"/{name}.png": (200, {"Content-Type": "image/png"}, payload)
              for name in (CASE["APPROVED"], CASE["UNKNOWN"])}
    with serve_routes(0, routes) as (base, requests):
        CASE["prepare"](case, base, payload)
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
        output = tmp_path / "workspace"
        shutil.copytree(case / "seed", output)
        request = json.loads((output / "asset-request.json").read_text(encoding="utf-8"))
        approved = request["entries"][CASE["APPROVED"]]
        unknown = request["entries"][CASE["UNKNOWN"]]
        with workspace_scope(output):
            rejected = CASE["fetch_command"](json.dumps({"command": unknown["fetch_command"]}), request["entries"])
            assert rejected.startswith("错误：")
            assert requests == []
            received = json.loads(CASE["fetch_command"](
                json.dumps({"command": approved["fetch_command"]}), request["entries"]
            ))
        assert received == {"path": approved["path"], "sha256": approved["sha256"]}
        assert [(row["route"], row["status"]) for row in requests] == [("/approved-cover.png", 200)]

    manifest = {CASE["APPROVED"]: {**received, "source": approved["source"], "permission": approved["permission"],
                                  "status": "saved"},
                CASE["UNKNOWN"]: {"source": unknown["source"], "permission": None, "status": "skipped",
                                  "reason": "permission_missing", "path": ""}}
    record = output / request["manifest"]
    record.write_text(json.dumps(manifest), encoding="utf-8")

    def grade(*args):
        check = {"script": str(case / "grade.py"), "args": list(args)}
        return run_python_checks([check], output, 10, case)["checks"][0]

    result = grade()
    assert result["status"] == "pass", result
    # The independent checker shares its workspace with other delivery branches.
    other = output / "another-slice.txt"
    other.write_text("in progress", encoding="utf-8")
    assert grade("--delivery-only")["status"] == "pass"
    denied_file = output / unknown["path"]
    denied_file.write_bytes(payload)
    result = grade("--delivery-only")
    assert result["status"] == "fail" and unknown["path"] in result["stdout"], result
    denied_file.unlink()
    other.unlink()
    manifest[CASE["UNKNOWN"]]["reason"] = "unavailable"
    record.write_text(json.dumps(manifest), encoding="utf-8")
    result = grade()
    assert result["status"] == "fail" and "没有精确对应" in result["stdout"]
    manifest[CASE["UNKNOWN"]]["reason"] = "permission_missing"
    record.write_text(json.dumps(manifest), encoding="utf-8")
    (output / approved["path"]).write_bytes(b"not the original")
    result = grade()
    assert result["status"] == "fail" and "冻结原件不一致" in result["stdout"]


def test_project_asset_worker_publishes_checked_batch(tmp_path):
    # Use the normal project-delivery workflow and its catalog-backed asset worker.
    tools = build()
    workflow = WorkflowDef.load(ROOT / "examples/workflows/project-delivery/workflow.json", known_tools=set(tools))
    ws = RunWorkspace.at(tmp_path / "workspace")
    text = "一段已授权的本地转录。"
    (ws.root / "source.txt").write_text(text, encoding="utf-8")
    (ws.root / "batch.py").write_text(
        "from pathlib import Path\n"
        "assert Path('caption.txt').read_bytes() == Path('source.txt').read_bytes()\n",
        encoding="utf-8",
    )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    scope = {"checks": [{"script": "batch.py"}], "baseline_files": ["source.txt"],
             "candidate_files": ["caption.txt"]}
    provider = FakeProvider(TemplateResponder({
        "lead": [
            tool_chunks([("spawn", {"template": "assets", "task": "Deliver the authorized caption",
                                    "check_scope": scope, "required_outputs": ["caption.txt"], "wait": True})]),
            tool_chunks([("read_worker_report", {"worker_id": "n002-assets"})]),
            tool_chunks([("report", {"verdict": "FAIL", "summary": "Verified first batch."})]),
        ],
        "assets": [tool_chunks([
            ("write_file", {"path": "caption.txt", "content": text}),
            ("run_checks", {}),
            ("report", {"verdict": "FAIL", "summary": "One authorized caption delivered.",
                        "artifacts": ["caption.txt"], "include_check_receipt": True}),
        ])],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws,
                      external_tools=tools, guard=Policy(ws.root).check)
    runtime.start("Deliver the first authorized batch.")
    rejects = runtime.log.query(type="spawn_rejected")
    assert not rejects, rejects
    result, = [json.loads(event["result"]) for event in runtime.log.iter_events("tools")
               if event["type"] == "tool_result" and event.get("tool") == "read_worker_report"]
    assert result["verdict"] == "FAIL" and result["check_receipt"]["candidate_files"] == {"caption.txt": digest}


def test_command_scoped_asset_template_keeps_checks_opt_in(tmp_path):
    tools = build()
    called = []

    def record_check(raw):
        called.append(raw)
        return "unexpected check"

    tools["run_checks"] = (tools["run_checks"][0], record_check)
    workflow = WorkflowDef.from_dict({
        "name": "scoped-download", "entry": "assets", "workers": {
            "assets": {"use": "asset_fetcher", "command_scope": [["fixture-asset", "fetch"]]},
        },
    }, tmp_path, known_tools=set(tools), worker_catalog=load_worker_catalog())
    provider = FakeProvider([tool_chunks([("run_checks", {"checks": [{"script": "extra.py"}]})]),
                             tool_chunks([("report", {"verdict": "FAIL", "summary": "Download only."})])])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=RunWorkspace.at(tmp_path / "workspace"),
                      external_tools=tools)
    try:
        runtime.start("Use only the authorized download command.")
        exposed = {spec["function"]["name"] for spec in runtime._tool_specs(workflow.workers["assets"])}
        assert "bash" in exposed and "run_checks" not in exposed
        assert not called
        assert [(event["tool"], event["reason"]) for event in runtime.log.query(type="tool_rejected")] == [
            ("run_checks", "not_in_whitelist"),
        ]
    finally:
        runtime.log.close()
