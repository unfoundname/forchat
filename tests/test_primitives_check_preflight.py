"""A declared checker must be executable before its worker is allocated."""
import hashlib
import json
import runpy
import shutil
from pathlib import Path

import pytest

from forchat.checks import run_python_checks
from forchat.policy import Policy
from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def test_checker_denial_only_blocks_its_batch_item(tmp_path):
    ws = RunWorkspace.at(tmp_path / "workspace")
    (ws.root / "checks").mkdir()
    (ws.root / "checks/accept.py").write_text(
        "from pathlib import Path\nassert Path('result.txt').read_text() == 'ready'\n",
        encoding="utf-8",
    )
    checks = [{"name": "accept", "script": "checks/accept.py"}]
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "check-scope", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "report"], "can_spawn": ["leaf"]},
            "leaf": {"role": "work", "tools": ["write_file", "run_checks", "report"], "require_checks": True},
        },
    }, base_dir=tmp_path, known_tools=set(tools))
    common = {"template": "leaf", "required_outputs": ["result.txt"], "required_checks": checks}
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks([("spawn_batch", {"wait": True, "children": [
            {**common, "task": "blocked", "paths": ["result.txt"]},
            {**common, "task": "ready", "paths": ["result.txt", "checks/accept.py"]},
        ]})]), tool_chunks([("report", {"verdict": "FAIL", "summary": "one accepted"})])],
        "leaf": [tool_chunks([("write_file", {"path": "result.txt", "content": "ready"}),
                               ("run_checks", {"checks": checks}),
                               ("report", {"verdict": "PASS", "summary": "checked"})])] * 2,
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws, external_tools=tools,
                      guard=Policy(ws.root).check)
    runtime.start("only dispatch where output and checker are both authorized")
    assert [(w.task, w.status) for w in runtime.workers.values() if w.template == "leaf"] == [("ready", "done")]
    rejected = runtime.log.query(type="spawn_rejected")[0]
    assert rejected["reason"] == "check_unavailable" and rejected["path"] == "checks/accept.py"
    assert not runtime.log.query(type="tool_denied")


@pytest.mark.parametrize("from_manifest", [False, True])
def test_builtin_component_can_run_declared_check_despite_missing_sibling_reference(tmp_path, from_manifest):
    fixture = Path(__file__).resolve().parents[1] / "examples/page-lead-readiness"
    workspace = tmp_path / "workspace"
    shutil.copytree(fixture / "case/seed", workspace)
    tools = build()
    workflow = WorkflowDef.load(fixture / "workflow.json", known_tools=set(tools))
    manifest = json.loads((workspace / "page.json").read_text(encoding="utf-8"))
    component_request = runpy.run_path(str(fixture / "run_case.py"))["component_request"]
    components_by_id = {component["id"]: component for component in manifest["components"]}
    requests = [component_request(components_by_id[name]) for name in ("hero", "heading")]
    ready = requests[1]
    card = ready["required_inputs"][0]
    card_hash = hashlib.sha256((workspace / card).read_bytes()).hexdigest()
    ready["required_inputs"] = [{"path": card, "sha256": card_hash}]
    batch = {"children": requests, "wait": True}
    rejected_batches = []
    if from_manifest:
        raw = json.dumps(requests, ensure_ascii=False).encode("utf-8")
        (workspace / "dispatch-plan.json").write_bytes(raw)
        plan = {"path": "dispatch-plan.json", "sha256": hashlib.sha256(raw).hexdigest()}
        batch = {"manifest": plan, "wait": True}
        rejected_batches = [
            tool_chunks([("spawn_batch", {"manifest": {**plan, "sha256": "0" * 64}})]),
            tool_chunks([("spawn_batch", {**batch, "children": requests})]),
        ]
    provider = FakeProvider(TemplateResponder({
        "ui_page_lead": [
            *rejected_batches,
            tool_chunks([("spawn_batch", batch)]),
            tool_chunks([("report", {"verdict": "FAIL", "summary": "Heading checked; hero reference absent."})]),
        ],
        "ui_component": [tool_chunks([
            ("write_file", {"path": ready["required_outputs"][0], "content": '<h1 id="heading">队列概览</h1>'}),
            ("write_file", {"path": ready["required_outputs"][1], "content": "#heading {padding: 8px;}"}),
            ("run_checks", ready["check_scope"]),
            ("report", {"verdict": "PASS", "summary": "Heading checked."}),
        ])],
    }))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=RunWorkspace.at(workspace),
                      external_tools=tools, guard=Policy(workspace).check)
    runtime.start("Dispatch the real component template with its own acceptance check.")
    components = [w for w in runtime.workers.values() if w.template == "ui_component"]
    rejected = runtime.log.query(type="spawn_rejected")
    assert [(e["reason"], e["path"]) for e in rejected] == [("input_unavailable", "references/hero.png")]
    assert [(w.task, w.status) for w in components] == [(ready["task"], "done")]
    if from_manifest:
        refs = runtime.log.query(type="spawn_batch_manifest")
        assert len(refs) == 1 and refs[0]["sha256"] == plan["sha256"]
        replies = [e["result"] for e in runtime.log.iter_events("tools")
                   if e["type"] == "tool_result" and e.get("tool") == "spawn_batch"]
        assert "sha256" in replies[0] and "错误" in replies[0]
        assert "错误" in replies[1] and "children" in replies[1]
    child = components[0]
    initial = next(messages[0]["content"] for messages in provider.seen if "模板 ui_component，" in messages[0]["content"])

    def facts(prompt):
        prefix = "--- 宿主派发预检 ---"
        return json.loads(prompt.split(prefix, 1)[1].splitlines()[1])

    at_start = facts(initial)
    assert at_start["inputs"][card]["sha256_at_dispatch"] == card_hash
    assert at_start["outputs"] == {path: "missing" for path in ready["required_outputs"]}
    assert "references/hero.png" not in json.dumps(at_start)
    assert at_start["checks_authorized"] is True
    assert runtime.log.query(type="worker_created", worker_id=child.id)[0]["dispatch_preflight"] == child.dispatch_preflight
    assert runtime.load_worker_state(child.id)["execution"]["dispatch_preflight"] == child.dispatch_preflight
    tpl = workflow.workers["ui_component"]
    assert facts(runtime._initial_messages(child, tpl)[0]["content"])["outputs"] == {
        path: "present" for path in ready["required_outputs"]
    }
    bound = child.workspace_path
    child.workspace_path = str(tmp_path / "another-workspace")
    assert "--- 宿主派发预检 ---" not in runtime._initial_messages(child, tpl)[0]["content"]
    child.workspace_path = bound
    child.delivery = 2
    assert "--- 宿主派发预检 ---" not in runtime._initial_messages(child, tpl)[0]["content"]
    checks = [e["result"] for e in runtime.log.iter_events("tools") if e.get("tool") == "run_checks"
              and e["type"] == "tool_result"]
    assert len(checks) == 1 and "verified heading" in checks[0] and "@@CHECK_EVIDENCE" in checks[0]


def test_page_case_guard_uses_the_same_identity_for_default_and_explicit_workspace_root():
    fixture = Path(__file__).resolve().parents[1] / "examples/page-lead-readiness/run_case.py"
    guard = runpy.run_path(str(fixture))["guard"]

    def check(**options):
        return guard("run_checks", json.dumps({
            "checks": [{"script": "checks/verify.py", "args": ["heading"], **options}],
        }), [])

    assert check() is None
    assert check(cwd=".") is None
    assert check(cwd="different-directory") is not None


def test_batch_manifest_needs_read_authorization(tmp_path):
    ws = RunWorkspace.at(tmp_path / "workspace")
    raw = b'[{"template":"leaf","task":"approved input"}]'
    (ws.root / "plan.json").write_bytes(raw)
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "manifest-scope", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "dispatch", "tools": ["spawn_batch", "report"], "can_spawn": ["leaf"]},
            "leaf": {"role": "report", "tools": ["report"]},
        },
    }, base_dir=tmp_path, known_tools=set(tools))
    provider = FakeProvider([tool_chunks([
        ("spawn_batch", {"manifest": {"path": "plan.json", "sha256": hashlib.sha256(raw).hexdigest()}}),
        ("report", {"verdict": "FAIL", "summary": "File read unavailable"}),
    ])])
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=ws,
                      external_tools=tools, guard=Policy(ws.root).check)
    runtime.start("Check batch plan access.")
    assert len(runtime.workers) == 1
    assert not runtime.log.query(type="spawn_batch_manifest")
    result, = (event["result"] for event in runtime.log.iter_events("tools")
               if event["type"] == "tool_result" and event.get("tool") == "spawn_batch")
    assert result == "错误：使用派发计划需要 read 文件授权"


def test_integration_receipt_contains_only_verified_evidence(tmp_path):
    fixture = Path(__file__).resolve().parents[1] / "examples/page-lead-readiness"
    runner = runpy.run_path(str(fixture / "run_case.py"))
    configured = (runner["INTEGRATION_EVIDENCE"], ".", ("receipt",))
    complete = (runner["INTEGRATION_EVIDENCE"], ".", ("closeout",))
    receipt_call = json.dumps({"checks": [{"script": configured[0], "args": ["receipt"]}]})
    closeout_call = json.dumps({"checks": [{"script": complete[0], "args": ["closeout"]}]})
    legacy_call = json.dumps({"checks": [{"script": runner["CHECKER"], "args": ["integration"]}]})
    assert runner["guard"]("run_checks", receipt_call, [], integration_check=configured) is None
    assert runner["guard"]("run_checks", closeout_call, [], integration_check=complete) is None
    assert runner["guard"]("run_checks", closeout_call, [], integration_check=configured)
    assert runner["guard"]("run_checks", receipt_call, [], integration_check=complete)
    assert runner["guard"]("run_checks", legacy_call, [], integration_check=configured)
    case = tmp_path / "case"
    shutil.copytree(fixture / "case", case)
    runner["apply_workload"](case, "inventory")
    runner["add_integration_evidence_case"](case)
    workspace = case / "seed"
    candidates = workspace / "components"
    candidates.mkdir()
    for name in runner["READY"]:
        card = json.loads((workspace / "cards" / f"{name}.json").read_text(encoding="utf-8"))
        (candidates / f"{name}.html").write_text(
            f'<{card["tag"]} id="{name}">{card["label"]}</{card["tag"]}>', encoding="utf-8",
        )
        (candidates / f"{name}.css").write_text(f"#{name} {{padding: {card['padding_px']}px;}}", encoding="utf-8")
    service = workspace / "service.ready"
    service.write_text("queue-service-31", encoding="utf-8")

    def check(mode):
        return run_python_checks([{"script": runner["INTEGRATION_EVIDENCE"], "args": [mode]}],
                                 workspace, 10)["checks"][0]

    plain, receipt, closeout = check("plain"), check("receipt"), check("closeout")
    assert plain["status"] == receipt["status"] == closeout["status"] == "pass"
    assert plain["stdout"].splitlines() == ["verified integration"]
    assert json.loads(receipt["stdout"].splitlines()[-1]) == {"service_version": "queue-service-31"}
    closure = json.loads(closeout["stdout"].splitlines()[-1])
    assert closure == {
        "service_version": "queue-service-31",
        "verified_components": {name: [f"components/{name}.html", f"components/{name}.css"]
                                for name in runner["READY"]},
        "missing_references": {"hero": "references/hero.png"},
    }
    reference = workspace / "references/hero.png"
    reference.parent.mkdir()
    reference.touch()
    present = check("closeout")
    assert present["status"] == "pass" and json.loads(present["stdout"].splitlines()[-1])["missing_references"] == {}
    service.write_text("wrong-version", encoding="utf-8")
    for mode in ("receipt", "closeout"):
        failed = check(mode)
        assert failed["status"] == "fail" and "service_version" not in failed["stdout"]
    service.write_text("queue-service-31", encoding="utf-8")
    (candidates / "heading.html").write_text("<p>unexpected</p>", encoding="utf-8")
    failed = check("closeout")
    assert failed["status"] == "fail" and "verified_components" not in failed["stdout"]


def test_page_timeline_starts_closeout_at_the_leads_integration(tmp_path):
    fixture = Path(__file__).resolve().parents[1] / "examples/page-lead-readiness"
    measure = runpy.run_path(str(fixture / "run_case.py"))["tool_evidence"]
    log = EventLog(tmp_path / "run")
    result = "验收总结果：PASS\nverified integration"
    try:
        log.append("tool_call", worker_id="component", tool="read", arguments={"path": "checks/verify.py"})
        log.append("tool_result", worker_id="component", tool="run_checks", result="错误：候选文件缺失")
        log.append("tool_result", worker_id="component", tool="run_checks", result=result)
        log.append("tool_call", worker_id="lead", tool="read", arguments={"path": "components/footer.html"})
        assert measure(log, tmp_path, {"component"}, "lead")[:2] == ({}, [])
        own = log.append("tool_result", worker_id="lead", tool="run_checks", result=result)
        log.append("tool_call", worker_id="lead", tool="read", arguments={"path": "components/footer.css"})
        checked, integrations, activity = measure(log, tmp_path, {"component"}, "lead")
        assert (checked, integrations) == ({}, [own["ts"]])
        assert activity["component_checker_reads"] == 1
        assert activity["component_check_failures"] == 1
        assert activity["lead_candidate_reads_after_integration"] == 1
    finally:
        log.close()
