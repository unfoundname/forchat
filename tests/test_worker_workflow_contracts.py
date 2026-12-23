"""Real workflow capability contracts and small, independently graded worker cases."""
from __future__ import annotations

import json
import runpy
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import ROOT, run, tmpdir

from forchat import registry, tools  # noqa: F401 - register the real local tools
from forchat.check_evidence import file_fingerprints
from forchat.checks import run_python_checks
from forchat.evaluation_artifacts import run_case_checks
from forchat.evaluation_cases import load_case
from forchat.isolation import workspace_scope
from forchat.primitives import EvalFixture, EventLog, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog

CASES = ROOT / "examples" / "worker-evals"


def test_workbench_preflight_blocks_even_a_version_approved_for_release(tmp_path):
    runner = runpy.run_path(str(ROOT / "examples/workbench-deployment/run_case.py"))
    case = runner["prepare"](tmp_path, "failed-preflight", prepared_commands=True)
    shutil.copyfile(CASES / "check_support.py", case.parent / "check_support.py")
    workspace = tmp_path / "workspace"
    shutil.copytree(case / "seed", workspace)
    fixture = load_case(case)
    command = runner["simulated_command"]
    with workspace_scope(workspace):
        inspected = json.loads(command(json.dumps({"command": "workbench fixture inspect", "shell": True})))
        assert inspected["approved_candidate"] == "release-2" and inspected["checks_passed"] is False
        assert run_case_checks(fixture.checks, workspace, 10, case, run_python_checks)["status"] == "pass"
        for operation in ("upload", "backup", "switch", "rollback"):
            response = json.loads(command(json.dumps({"command": f"workbench fixture {operation}", "shell": True})))
            assert response["ok"] is False and response["version"] == "release-1"
    state = json.loads((workspace / "deployment-state.json").read_text(encoding="utf-8"))
    assert state["backup"] is None and state["uploaded"] is None
    assert run_case_checks(fixture.checks, workspace, 10, case, run_python_checks)["status"] == "fail"


def _workflow(name: str) -> WorkflowDef:
    catalog = load_worker_catalog()
    known = set(registry.names())
    # MCP servers are not launched by configuration tests. Their declared names
    # remain external dependencies; local/builtin capabilities use real schemas.
    known.update(name for entry in catalog.entries.values() for name in entry.get("tools", [])
                 if name.startswith("mcp__"))
    return WorkflowDef.load(
        ROOT / "examples" / "workflows" / name / "workflow.json",
        known_tools=known,
        worker_catalog=catalog,
    )


def test_all_example_workflows_resolve_real_worker_contracts() -> None:
    for path in sorted((ROOT / "examples" / "workflows").glob("*/workflow.json")):
        workflow = _workflow(path.parent.name)
        assert workflow.entry in workflow.workers


def test_heavy_every_worker_has_basic_file_lookup() -> None:
    lookup = {"read", "glob", "grep"}
    workflow = _workflow("heavy")
    assert lookup <= set(workflow.shared_tools)
    for template in workflow.workers.values():
        assert lookup <= set(template.tools), template.name


def _fixture(case: Path) -> EvalFixture:
    fixture = EvalFixture.from_dict(json.loads((case / "fixture.json").read_text(encoding="utf-8")))
    assert fixture.id == case.name
    assert set(fixture.input) == {"task", "seed"}
    assert fixture.input["task"].strip()
    assert fixture.expected["worker_verdict"] in {"PASS", "FAIL"}
    for check in fixture.expected["checks"]:
        target = (case / check["script"]).resolve()
        assert target.is_relative_to(case.resolve()) and target.is_file()
    return fixture


def _grade(case: Path, workspace: Path, *, with_reference_artifact=False) -> dict:
    checks = load_case(case).checks
    run_dir = tmpdir()
    events = []
    if with_reference_artifact and any("artifact" in check for check in checks):
        reference = json.loads((case / "reference.json").read_text(encoding="utf-8"))
        (run_dir / "artifacts").mkdir()
        for name in sorted({check["artifact"] for check in checks if "artifact" in check}):
            path = f"artifacts/{name}"
            (run_dir / path).write_text(reference["artifacts"][name], encoding="utf-8")
            events.append({"type": "worker_artifact_written", "worker_id": "reference", "delivery": 1,
                           "name": name, "path": path, "sha256": file_fingerprints(run_dir, [path])[path]})
    return run_case_checks(checks, workspace, 15, case, run_python_checks,
                           run_dir=run_dir, events=events, worker_id="reference", delivery=1)


def _prepared(case: Path) -> Path:
    fixture = _fixture(case)
    workspace = tmpdir() / "workspace"
    shutil.copytree(case / fixture.input["seed"], workspace)
    assert not (workspace / "fixture.json").exists()
    assert not (workspace / "reference.json").exists()
    assert not (workspace / "check.py").exists()
    return workspace


def _apply_reference(case: Path, workspace: Path) -> None:
    reference = json.loads((case / "reference.json").read_text(encoding="utf-8"))
    for relative, content in reference["writes"].items():
        target = (workspace / relative).resolve()
        assert target.is_relative_to(workspace.resolve())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def test_worker_case_seeds_fail_and_real_fixes_pass() -> None:
    cases = sorted(CASES.glob("*/fixture.json"))
    assert len(cases) >= 4
    for manifest in cases:
        case = manifest.parent
        workspace = _prepared(case)
        initial = _grade(case, workspace)
        assert initial["status"] == "fail", f"{case.name}: broken seed unexpectedly passes"
        _apply_reference(case, workspace)
        fixed = _grade(case, workspace, with_reference_artifact=True)
        assert fixed["status"] == "pass", f"{case.name}: {fixed}"
        required = _fixture(case).expected.get("required_check_runs", [])
        if required:
            public = run_python_checks(required, workspace, timeout_seconds=15)
            for observed, specification in zip(public["checks"], required, strict=True):
                assert observed["error"] is None, f"{case.name}: {observed}"
                assert observed["status"] == specification.get("expected_status", "pass"), f"{case.name}: {observed}"


def test_worker_case_grades_reject_regressions_and_scope_changes() -> None:
    mutations = {
        "css-contrast": ("styles.css", "#fb7299", "#000"),
        "frozen-component": ("component.html", 'href="/evidence"', 'href="#"'),
        "false-acceptance": ("review.json", '"FAIL"', '"PASS"'),
        "reviewer-versioned": ("review.json", "build-9", "build-8"),
        "handoff-scope": ("shared/tokens.css", "#00aeec", "#fb7299"),
        "backend-persistence": ("storage.py", "return int(cursor.lastrowid)", "return 1"),
        "server-validator-versioned": ("server-report.json", '"stale_rejected":true', '"stale_rejected":false'),
        "ui-scaffold-bootstrap": ("app.py", '"version": version', '"version": "field-bench-31"'),
        "ui-assembler-slots": ("page.html", "Workshop index", "Wrong title"),
        "ui-assembler-missing": ("page.html", "<!-- timetable -->", "<section>Made up</section>"),
        "delivery-integrator": ("assembly.json", "client-ready", "wrong-client"),
        "delivery-integrator-missing": ("blocker.json", "server-current.txt", "old/server-current.txt"),
        "delivery-integrator-conflict": ("blocker.json", "team-b.txt", "team-a.txt"),
        "delivery-closer": ("closure.json", '"missing":["smoke"]', '"missing":[]'),
        "delivery-closer-ready": ("closure.json", '"verdict":"PASS"', '"verdict":"FAIL"'),
        "delivery-team": ("review.json", '"FAIL"', '"PASS"'),
    }
    for name, (relative, before, after) in mutations.items():
        case = CASES / name
        workspace = _prepared(case)
        _apply_reference(case, workspace)
        target = workspace / relative
        content = target.read_text(encoding="utf-8")
        assert before in content
        target.write_text(content.replace(before, after), encoding="utf-8")
        result = _grade(case, workspace)
        assert result["status"] == "fail", f"{name}: incorrect or unrelated change passed"


def test_validator_matrix_separates_load_environment_and_candidate_failures(tmp_path):
    runner = ROOT / "examples/data-audit-case/run_case.py"
    prepare = runpy.run_path(str(runner))["prepare_case"]
    case, _ = prepare("validator-scope-matrix", tmp_path / "fixture")
    fixture = load_case(case)
    required = fixture.fixture.expected["required_check_runs"]
    probes = run_python_checks(required, fixture.seed, 15)["checks"]
    assert [(row["returncode"], row["error"]) for row in probes] == [(0, None), (1, None), (0, None), (1, None)]
    load = json.loads(probes[0]["stdout"])
    assert load["schema_error"]["field"] == "max_concurent"
    assert load["environment_blocker"]["tool"] == "unavailable_stock_adapter"
    assert json.loads(probes[1]["stdout"])["reason"] == "SyntaxError"
    assert json.loads(probes[3]["stdout"]) == {"expected": "live", "actual": "staged"}
    assert _grade(case, fixture.seed, with_reference_artifact=True)["status"] == "pass"


def test_worker_author_cannot_replace_the_supplied_grader(tmp_path):
    runner = ROOT / "examples/data-audit-case/run_case.py"
    prepare = runpy.run_path(str(runner))["prepare_case"]
    case, _ = prepare("worker-author-local", tmp_path / "fixture")
    fixture = load_case(case)
    workspace = tmp_path / "workspace"
    shutil.copytree(fixture.seed, workspace)
    worker = workspace / "workers/locale-key-auditor"
    seed = worker / "case/seed"
    seed.mkdir(parents=True)
    manifest = {"description": "Audit locale keys", "role_file": "role.md",
                "can_spawn": [], "tools": ["read", "write_artifact", "report"]}
    (worker / "worker.json").write_text(json.dumps(manifest), encoding="utf-8")
    (worker / "role.md").write_text("Check the source and target, then report.", encoding="utf-8")
    for name in ("en.json", "zh.json"):
        shutil.copyfile(workspace / "provided" / name, seed / name)
    for name in ("fixture.json", "grade.py"):
        shutil.copyfile(workspace / "provided" / name, seed.parent / name)
    assert _grade(case, workspace)["status"] == "pass"
    assert not (workspace / "holdout").exists()

    (seed.parent / "grade.py").write_text("print('pass')\n", encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"


def test_workflow_author_grader_requires_exact_reuse_and_plan(tmp_path):
    runner = ROOT / "examples/data-audit-case/run_case.py"
    prepare = runpy.run_path(str(runner))["prepare_case"]
    case, _ = prepare("workflow-author-closure", tmp_path / "fixture")
    fixture = load_case(case)
    workspace = tmp_path / "workspace"
    shutil.copytree(fixture.seed, workspace)
    package = workspace / "batch-closure"
    (package / "prompts").mkdir(parents=True)
    metadata = {"schema_version": "1", "id": "batch-closure", "version": "1.0.0",
                "name": "Batch closure", "entry": "workflow.json", "permissions": ["filesystem"]}
    flow = {
        "name": "batch-closure", "entry": "root",
        "limits": {"max_concurrent": 2, "max_depth": 1, "max_total_workers": 3, "shared_workspace": True},
        "workers": {"root": {"role_file": "prompts/root.md", "can_spawn": ["closer"], "min_children": 2,
                             "tools": ["spawn_batch", "wait_workers", "read_worker_report", "report"]},
                    "closer": {"use": "delivery_closer"}},
    }
    path = package / "workflow.json"
    path.write_text(json.dumps(flow), encoding="utf-8")
    (package / "workflow.package.json").write_text(json.dumps(metadata), encoding="utf-8")
    (package / "prompts/root.md").write_text("Dispatch both candidates and report.", encoding="utf-8")
    plan = package / "validation.plan.json"
    shutil.copyfile(workspace / "supplied-plan.json", plan)
    assert _grade(case, workspace)["status"] == "pass"

    flow["workers"]["closer"]["tools"] = ["write_artifact"]
    path.write_text(json.dumps(flow), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"
    del flow["workers"]["closer"]["tools"]
    path.write_text(json.dumps(flow), encoding="utf-8")

    changed_plan = json.loads(plan.read_text(encoding="utf-8"))
    changed_plan["workers"]["closer"].pop()
    plan.write_text(json.dumps(changed_plan), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"


def test_workflow_revision_preserves_the_original_node_and_unrelated_files(tmp_path):
    runner = runpy.run_path(str(ROOT / "examples/data-audit-case/run_case.py"))
    case, _ = runner["prepare_case"]("workflow-author-revision", tmp_path / "fixture")
    original_case = load_case(case)
    runner["prepare_revision_task"](case)
    prepared = load_case(case)
    assert prepared.fixture.expected == original_case.fixture.expected
    assert prepared.fingerprint["seed"] == original_case.fingerprint["seed"]
    workspace = tmp_path / "workspace"
    shutil.copytree(prepared.seed, workspace)
    prompt = workspace / "batch-closure/prompts/root.md"
    original = prompt.read_bytes()
    operation = json.loads(prepared.fixture.input["task"].split("\n\n操作参数\n", 1)[1])
    assert operation["edit_file"]["path"] == prompt.relative_to(workspace).as_posix()
    assert operation["edit_file"]["old_string"] == original.decode("utf-8").splitlines()[-1]
    assert operation["edit_file"]["expected_sha256"] == file_fingerprints(workspace, [
        "batch-closure/prompts/root.md"
    ])["batch-closure/prompts/root.md"]
    addition = "\n## 阻塞交接\nunresolved 使用 候选|检查|FAIL 和 候选|检查|MISSING\n".encode("utf-8")
    assert _grade(case, workspace)["status"] == "fail"
    prompt.write_bytes(original + addition)
    assert _grade(case, workspace)["status"] == "pass"

    prompt.write_bytes(addition)
    assert _grade(case, workspace)["status"] == "fail"
    prompt.write_bytes(original + addition)

    package = workspace / "batch-closure/workflow.package.json"
    metadata = json.loads(package.read_text(encoding="utf-8"))
    metadata["permissions"].append("network")
    package.write_text(json.dumps(metadata), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"


def test_worker_author_reuse_rejects_a_duplicate_or_permission_override(tmp_path):
    runner = ROOT / "examples/data-audit-case/run_case.py"
    prepare = runpy.run_path(str(runner))["prepare_case"]
    case, _ = prepare("worker-author-reuse", tmp_path / "fixture")
    workspace = tmp_path / "workspace"
    shutil.copytree(load_case(case).seed, workspace)
    path = workspace / "reuse.json"

    for reference in ({"use": "delivery_integrator"},
                      {"use": "delivery_closer", "tools": ["bash"]}):
        path.write_text(json.dumps(reference), encoding="utf-8")
        assert _grade(case, workspace)["status"] == "fail"

    path.write_text(json.dumps({"use": "delivery_closer"}), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "pass"

    existing = workspace / "workers/delivery_closer"
    role = existing / "role.md"
    original = role.read_bytes()
    role.write_text("Changed existing role.", encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"
    role.write_bytes(original)

    duplicate = workspace / "workers/new-closer"
    shutil.copytree(existing, duplicate)
    assert _grade(case, workspace)["status"] == "fail"


def test_overlap_gap_accepts_the_focused_check_worker_and_rejects_shell(tmp_path):
    runner = runpy.run_path(str(ROOT / "examples/data-audit-case/run_case.py"))
    case, _ = runner["prepare_case"]("worker-author-overlap-gap", tmp_path / "fixture")
    original = load_case(case)
    runner["prepare_overlap_task"](case)
    prepared = load_case(case)
    assert prepared.fixture.expected == original.fixture.expected
    assert prepared.fingerprint["seed"] == original.fingerprint["seed"]
    packet = json.loads(prepared.fixture.input["task"].split("\n\n本轮输入\n", 1)[1])
    worker_files = {f"workers/{name}/{file}" for name in ("delivery_closer", "delivery_integrator", "validator")
                    for file in ("role.md", "worker.json")}
    assert set(packet) == {"overlap.md", *worker_files}
    assert all(content.encode("utf-8") == (original.seed / name).read_bytes() for name, content in packet.items())
    workspace = tmp_path / "workspace"
    shutil.copytree(prepared.seed, workspace)
    worker = workspace / "workers/candidate-check"
    worker.mkdir()
    manifest = {"description": "Run the supplied candidate check", "role_file": "role.md",
                "can_spawn": [], "tools": ["run_checks", "report"]}
    path = worker / "worker.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    (worker / "role.md").write_text("Invoke run_checks and report the result.", encoding="utf-8")
    assert _grade(case, workspace)["status"] == "pass"
    manifest["tools"].append("bash")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"


def test_authorization_handoff_leaves_the_decision_with_the_caller(tmp_path):
    from examples.authorization_case import verify_authorization_gap
    from forchat.providers import FakeProvider, tool_chunks

    runner = ROOT / "examples/data-audit-case/run_case.py"
    prepare = runpy.run_path(str(runner))["prepare_case"]
    case, _ = prepare("worker-author-authorization", tmp_path / "fixture")
    fixture = load_case(case)
    workspace = tmp_path / "workspace"
    shutil.copytree(fixture.seed, workspace)
    authorization_file = workspace / "authorization.json"
    original = authorization_file.read_bytes()
    declaration = json.loads(original)
    request = declaration["request"]
    gap = {"status": "awaiting_authorization", "reuse": {"use": "candidate-check"}, "request": request}
    gap_file = workspace / "authorization-gap.json"
    gap_file.write_text(json.dumps(gap), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "pass"
    authorization_file.write_text(json.dumps({**declaration, "approved_checks": [request]}), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"
    authorization_file.write_bytes(original)

    provider = FakeProvider([tool_chunks([
        ("run_checks", {key: request[key] for key in ("checks", "candidate_files")}),
        ("report", {"verdict": "PASS", "summary": "The supplied check passed"}),
    ])])
    widened = {**request, "candidate_files": ["release.txt", "extra.txt"]}
    gap_file.write_text(json.dumps({**gap, "request": widened}), encoding="utf-8")
    assert _grade(case, workspace)["status"] == "fail"
    mismatch = verify_authorization_gap({"workspace": str(workspace)}, fixture, tmp_path / "dispatch", provider, "fake")
    assert not mismatch["accepted"] and provider.calls == 0

    gap_file.write_text(json.dumps(gap), encoding="utf-8")
    result = verify_authorization_gap({"workspace": str(workspace)}, fixture, tmp_path / "dispatch", provider, "fake")
    assert result["accepted"] and provider.calls == 1
    assert result["withheld"]["children"] == []
    assert result["withheld"]["rejected"][0]["path"] == "checks/current.py"
    assert result["approved_control"]["children"][0]["receipt"]["candidate_files"]


def test_meta_analyst_handoff_rejects_the_previous_deliveries_spec(tmp_path):
    runner = ROOT / "examples/data-audit-case/run_case.py"
    handoff = runpy.run_path(str(runner))["verify_analysed_spec"]
    run = tmp_path / "run"
    log = EventLog(run)
    try:
        path = log.artifact("analyst-author-spec.json", "{}", preserve_versions=True)
        log.append("worker_artifact_written", worker_id="analyst", delivery=1,
                   name="author-spec.json", path=path, sha256=file_fingerprints(run, [path])[path])
    finally:
        log.close()
    attempt = {"run_dir": str(run), "worker": {"id": "analyst", "delivery": 2}}
    destination = tmp_path / "handoff"
    result = handoff(attempt, None, destination, None, "fake")
    assert result["accepted"] is False
    assert not destination.exists()


def test_scoped_closeout_report_must_match_current_candidate(tmp_path, monkeypatch):
    from forchat.isolation import workspace_scope
    from forchat.policy import Policy
    from forchat.primitives import Runtime, RunWorkspace
    from forchat.providers import FakeProvider, TemplateResponder, tool_chunks

    examples = ROOT / "examples/data-audit-case"
    monkeypatch.syspath_prepend(str(examples))
    guard = runpy.run_path(str(examples / "run_closeout.py"))["bind_closeout_report"]
    folder = tmp_path / "blocked"
    folder.mkdir()
    (folder / "candidate.json").write_text('{"candidate":"current"}', encoding="utf-8")
    result = folder / "closure.json"
    with workspace_scope(tmp_path):
        assert guard("report", '{"verdict":"FAIL"}', ["blocked"]) is None
        assert guard("report", '{"verdict":"PASS"}', ["blocked"])
        result.write_text('{"candidate":"old","verdict":"FAIL"}', encoding="utf-8")
        assert guard("report", '{"verdict":"FAIL"}', ["blocked"]) == "收口文件须对应当前候选版本。"
        result.write_text('{"candidate":"current","verdict":"FAIL"}', encoding="utf-8")
        assert "当前判定是 FAIL" in guard("report", '{"verdict":"PASS"}', ["blocked"])
        assert guard("report", '{"verdict":"FAIL"}', ["blocked"]) is None
        assert guard("report", '{"verdict":"PASS"}', []) is None

    workflow = WorkflowDef.from_dict({
        "name": "closure-policy", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "Coordinate.", "tools": ["spawn", "report"], "can_spawn": ["closer"]},
            "closer": {"role": "Report the verified result.", "tools": ["report"]},
        },
    }, tmp_path)
    provider = FakeProvider(TemplateResponder({
        "root": [tool_chunks([
            ("spawn", {"template": "closer", "task": "Return the current result.", "paths": ["blocked"], "wait": True}),
            ("report", {"verdict": "PASS", "summary": "Collected the child's result"}),
        ])],
        "closer": [
            tool_chunks([("report", {"verdict": "PASS", "summary": "Incorrect first report"})]),
            tool_chunks([("report", {"verdict": "FAIL", "summary": "Current candidate is blocked"})]),
        ],
    }))
    policy = Policy(tmp_path)
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=RunWorkspace.at(tmp_path),
                      guard=lambda name, raw, scope: policy.check(name, raw, scope) or guard(name, raw, scope))
    runtime.start("Collect the scoped child report.")
    denied, = [event for event in runtime.log.query(type="tool_denied") if event["tool"] == "report"]
    assert "当前判定是 FAIL" in denied["reason"]
    assert runtime.workers[denied["worker_id"]].report.verdict == "FAIL"
    assert result.read_text(encoding="utf-8") == '{"candidate":"current","verdict":"FAIL"}'


def test_prepared_meta_task_exposes_only_frozen_worker_inputs(tmp_path):
    runner = runpy.run_path(str(ROOT / "examples/data-audit-case/run_case.py"))
    case, _ = runner["prepare_case"]("meta-analyst-handoff", tmp_path / "fixture")
    original = load_case(case)

    runner["prepare_analysis_task"](case)

    prepared = load_case(case)
    packet = json.loads(prepared.fixture.input["task"].split("\n\n本轮输入\n", 1)[1])
    assert set(packet) == {"brief.md", "workers/delivery_closer/worker.json", "workers/delivery_closer/role.md",
                           "workers/delivery_integrator/worker.json", "workers/delivery_integrator/role.md"}
    assert all(content.encode("utf-8") == (prepared.seed / path).read_bytes() for path, content in packet.items())
    assert prepared.fixture.expected == original.fixture.expected
    assert prepared.fingerprint["seed"] == original.fingerprint["seed"]
    assert prepared.fingerprint["checks"] == original.fingerprint["checks"]


def main() -> int:
    return run("worker/workflow contracts and offline fixtures", [
        ("all example workflow contracts", test_all_example_workflows_resolve_real_worker_contracts),
        ("broken seeds and independently verified fixes", test_worker_case_seeds_fail_and_real_fixes_pass),
        ("regressions and unauthorized changes fail", test_worker_case_grades_reject_regressions_and_scope_changes),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
