"""Heavy's frozen frontend and engineering contracts through the ordinary tool loop."""
import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_worker_workflow_contracts import _workflow

from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.dispatch_acceptance import (
    prepare_cases,
    review_candidate_problem,
)
from forchat.workflows.report_cases import case_report_problem


def test_heavy_inherits_model_window_and_isolates_delivery_roles():
    from forchat.providers.deepseek import DeepSeekProvider
    wf = _workflow("heavy")
    assert DeepSeekProvider().context_window("deepseek-flash") == 1_048_576
    assert all(role.context_tokens is None for role in wf.workers.values())
    assert {name for name, role in wf.workers.items() if not role.implementation_worktree} == {
        wf.entry, "ui_acceptance", "code_reviewer", "final_verify",
        "frontend_recheck", "frontend_repair", "candidate_review", "installed_verify"}
    assert wf.workers["candidate_review"].one_per_parent
    assert "write_file" not in wf.workers["candidate_review"].tools
    assert all("git" in role.tools for role in wf.workers.values() if role.implementation_worktree)


@pytest.mark.parametrize("only_page_leads", [False, True])
def test_single_and_batch_dispatch_expose_the_same_child_requirements(tmp_path, only_page_leads):
    wf = _workflow("heavy")
    lead = wf.workers["frontend_part"]
    if only_page_leads:
        lead = replace(lead, can_spawn=("ui_page_lead",), required_review="")
    worker = SimpleNamespace(check_scope={"checks": [{"script": "check.py"}]},
                             dispatch_preflight={}, report_draft={})
    rt = Runtime(wf, FakeProvider([]), tmp_path / "run", external_tools=build())
    try:
        schemas = {entry["function"]["name"]: entry["function"]["parameters"]
                   for entry in rt._tool_specs(lead, worker)}
        assert not {"spawn", "spawn_batch"}.intersection(schemas)
        children = schemas["dispatch"]["properties"]["children"]
        assert children["minItems"] == 1 and "maxItems" not in children
        batch = children["items"]
        properties = batch["properties"]
        assert properties["template"]["enum"] == list(lead.can_spawn)
        assert {"template", "task"} <= set(batch["required"])
        assert "check_scope.candidate_files" in properties["required_outputs"]["description"]
        assert "派 ui_page_lead 时必填" in properties["required_reads"]["description"]
        assert "每个检查名对应一个同名状态" in properties["acceptance_cases"]["description"]
        if only_page_leads:
            assert {"required_outputs", "required_reads", "check_scope", "acceptance_cases"} <= set(batch["required"])
            assert properties["required_outputs"]["minItems"] == properties["required_reads"]["minItems"] == 1
        else:
            assert batch["required"] == ["template", "task"]
            assert "派 ui_acceptance 时省略此字段" in properties["check_scope"]["description"]
            assert "派 ui_acceptance 时省略此字段" in properties["acceptance_cases"]["description"]
    finally:
        rt.scheduler.shutdown()
        rt.log.close()


def test_page_handoff_preserves_required_states(tmp_path):
    (tmp_path / "check.py").write_text("print('verified')", encoding="utf8")
    cases = [{"name": state, "setup": trigger, "expected": outcome} for state, trigger, outcome in (
        ("loading", "delay the response", "show a skeleton"), ("error", "reject the request", "offer retry"),
    )]
    scope = {"checks": [{"name": c["name"], "script": "check.py", "args": [c["name"]]} for c in cases],
             "candidate_files": ["view.tsx", "style.css"]}
    owner = SimpleNamespace(check_scope=scope, dispatch_preflight=None, scope=[])

    def prepare(args, candidate=scope):
        return prepare_cases(args, "review" if owner.dispatch_preflight else "states", owner, candidate, tmp_path, None, [])

    with pytest.raises(ValueError, match="acceptance_cases"):
        prepare({})
    with pytest.raises(ValueError, match="逐项覆盖"):
        prepare({"acceptance_cases": cases[:1]})
    owner.dispatch_preflight = prepare({"acceptance_cases": cases})
    with pytest.raises(ValueError, match="复核必须覆盖"):
        prepare({"acceptance_cases": cases[1:]})
    with pytest.raises(ValueError, match="复核必须覆盖"):
        prepare({}, {**scope, "candidate_files": ["view.tsx"]})
    observations = {c["name"]: {"status": "passed", "observation": c["expected"]} for c in cases}
    assert case_report_problem(owner, {"verdict": "PASS"})
    assert not case_report_problem(owner, {"verdict": "PASS", "case_results": observations})
    observations["error"]["status"] = "unverified"
    assert case_report_problem(owner, {"verdict": "PASS", "case_results": observations})
    with pytest.raises(ValueError, match="所有候选"):
        prepare_cases({}, "review", owner, scope, tmp_path, None, [])
    for path in scope["candidate_files"]:
        (tmp_path / path).write_text("candidate", encoding="utf8")
    reviewer = SimpleNamespace(dispatch_preflight=prepare_cases({}, "review", owner, scope, tmp_path, None, []))
    assert reviewer.dispatch_preflight["acceptance_cases"] == owner.dispatch_preflight["acceptance_cases"]
    paraphrased = [{**case, "expected": "weaker assertion"} for case in reversed(cases)]
    assert prepare({"acceptance_cases": paraphrased})["acceptance_cases"] == cases
    assert review_candidate_problem(reviewer, tmp_path) is None
    (tmp_path / "view.tsx").write_text("different version", encoding="utf8")
    assert review_candidate_problem(reviewer, tmp_path)


def test_coordinator_dispatch_points_command_cases_to_the_execution_worker(tmp_path):
    coordinator = SimpleNamespace(dispatch_preflight={})
    milestone = {"name": "build", "setup": "frozen source", "expected": "current package"}
    command = {**milestone, "command": ["pnpm", "build"], "inputs": ["package.json"]}
    with pytest.raises(ValueError, match="写入统筹 task"):
        prepare_cases({"acceptance_cases": [command]}, None, coordinator, None, tmp_path, None, [], coordinator=True)
    assert prepare_cases({"acceptance_cases": [milestone]}, None, coordinator, None, tmp_path, None, [],
                         coordinator=True)["acceptance_cases"] == [milestone]


def test_shared_entry_is_required_and_review_cannot_redirect_it(tmp_path):
    workflow = _workflow("heavy")
    entry = workflow.workers["ui_page_lead"].shared_check_script
    assert entry == workflow.workers["ui_acceptance"].shared_check_script == "checks/verify_surface.py"
    script = tmp_path / entry
    script.parent.mkdir()
    script.write_text("print('checked')", encoding="utf8")
    (tmp_path / "candidate").write_text("version", encoding="utf8")
    case = {"name": "submit", "setup": "open form", "expected": "saved"}
    check = {"name": "submit", "script": entry, "args": ["form", "submit"]}
    scope = {"candidate_files": ["candidate"], "checks": [check]}
    owner = SimpleNamespace(check_scope=scope, dispatch_preflight={}, scope=[])
    def prepare(mode, args, operation):
        return prepare_cases(args, mode, owner, {**scope, "checks": [operation]}, tmp_path, None, [],
                             shared_check_script=entry)
    with pytest.raises(ValueError, match="共享验收入口"):
        prepare("states", {"acceptance_cases": [case]}, {**check, "script": "other.py"})
    owner.dispatch_preflight = prepare("states", {"acceptance_cases": [case]}, check)
    with pytest.raises(ValueError, match="原派工"):
        prepare("review", {}, {**check, "args": ["unrelated"]})
    assert prepare("review", {}, check)["review_candidate"]["candidate"]


def test_report_names_missing_and_extra_cases_without_approving_them():
    owner = SimpleNamespace(dispatch_preflight={"acceptance_cases": [{"name": "owner:page-call"}]})
    observed = {"status": "passed", "observation": "The browser entered the expected state"}
    problem = case_report_problem(owner, {"verdict": "PASS", "case_results": {"call-window-ended": observed}})
    assert "缺少 owner:page-call" in problem and "多填 call-window-ended" in problem
    assert case_report_problem(owner, {"verdict": "PASS", "case_results": {"owner:page-call": observed}}) is None


def test_single_state_live_report_shape_binds_without_approving_unverified_state():
    from forchat.workflows.report_cases import normalize_case_report

    owner = SimpleNamespace(dispatch_preflight={"acceptance_cases": [{"name": "owner:page-call"}]})
    inline = {"verdict": "PASS", "case_results": {"status": "passed", "observation": "Ringing state observed"}}
    assert case_report_problem(owner, normalize_case_report(owner, inline)) is None
    inline["case_results"]["status"] = "unverified"
    assert "尚未通过" in case_report_problem(owner, normalize_case_report(owner, inline))
    owner.dispatch_preflight["acceptance_cases"].append({"name": "other"})
    assert normalize_case_report(owner, inline) is inline


def test_extra_passing_observation_is_kept_without_masking_any_failure():
    from forchat.workflows.report_cases import normalize_case_report

    owner = SimpleNamespace(dispatch_preflight={"acceptance_cases": [{"name": "owner:page-call"}]})
    observed = {"status": "passed", "observation": "The browser entered the expected state"}
    args = {"verdict": "PASS", "case_results": {"owner:page-call": observed.copy(), "call-window-ended": observed.copy()}}
    formatted = normalize_case_report(owner, args)
    assert list(formatted["case_results"]) == ["owner:page-call"]
    assert formatted["evidence"] == ["补充观察 call-window-ended：The browser entered the expected state"]
    assert case_report_problem(owner, formatted) is None
    args["case_results"]["call-window-ended"]["status"] = "failed"
    assert normalize_case_report(owner, args) is args
    assert case_report_problem(owner, args)


def test_coordinator_review_inherits_the_frozen_aggregate_suite(tmp_path):
    for script in ("design_system.py", "frontend_acceptance.py"):
        (tmp_path / script).write_text("print('checked')", encoding="utf8")
    (tmp_path / "renderer.tsx").write_text("const view = 'ready'", encoding="utf8")
    cases = [
        {"name": name, "setup": "Open current candidate", "expected": "All assertions pass"}
        for name in ("design_system", "frontend_acceptance", "Browser: keyboard")
    ]
    scope = {"candidate_files": ["renderer.tsx"], "checks": [
        {"name": name, "script": f"{name}.py"} for name in ("design_system", "frontend_acceptance")
    ]}
    parent = SimpleNamespace(check_scope=scope, dispatch_preflight={}, scope=[])
    parent.dispatch_preflight = prepare_cases(
        {"acceptance_cases": cases}, "states", parent, scope, tmp_path, None, [], coordinator=True,
    )

    def review(binding=scope, *, coordinator=True):
        return prepare_cases({}, "review", parent, binding, tmp_path, None, [],
                             shared_check_script="checks/verify_surface.py", coordinator=coordinator)

    reviewer = SimpleNamespace(dispatch_preflight=review())
    assert reviewer.dispatch_preflight["acceptance_cases"] == cases
    assert reviewer.dispatch_preflight["check_scope_baseline"] == parent.dispatch_preflight["check_scope_baseline"]
    results = {case["name"]: {"status": "passed", "observation": "Checked"} for case in cases[:-1]}
    assert "全部状态" in case_report_problem(reviewer, {"verdict": "PASS", "case_results": results})
    with pytest.raises(ValueError, match="共享验收入口"):
        review(coordinator=False)
    with pytest.raises(ValueError, match="原检查范围"):
        review({**scope, "checks": scope["checks"][:1]})
    (tmp_path / "design_system.py").write_text("print('changed')", encoding="utf8")
    with pytest.raises(ValueError, match="冻结基准已变化"):
        review()


@pytest.mark.parametrize("legacy_root", [False, True])
def test_standalone_frontend_can_spawn_direct_review_from_fixed_checks(tmp_path, monkeypatch, legacy_root):
    import json

    from forchat.policy import Policy
    from forchat.primitives import WorkflowDef

    workspace = RunWorkspace.at(tmp_path / "workspace")
    root = workspace.root
    names = ("设计系统", "渲染层测试")
    scripts = ("design_system.py", "frontend_acceptance.py")
    for script in scripts:
        (root / script).write_text("print('executed')", encoding="utf8")
    (root / "view.tsx").write_text("export const ready = true", encoding="utf8")
    scope = {"checks": [{"name": name, "script": script} for name, script in zip(names, scripts)],
             "candidate_files": ["view.tsx"]}
    (root / "scope.json").write_text(json.dumps({"frontend": scope}, ensure_ascii=False), encoding="utf8")
    tools = build()
    wf = WorkflowDef.from_dict({
        "name": "heavy", "entry": "frontend_part", "limits": {"shared_workspace": True},
        "workers": {
            "frontend_part": {"role": "Integrate frontend", "can_spawn": ["ui_acceptance"],
                              "dispatch_acceptance": "states", "require_checks": True,
                              "require_dispatch_check_scope": True,
                              "required_review": "ui_acceptance",
                              "check_scope_source": {"path": "scope.json", "key": "frontend"},
                              "tools": ["spawn", "run_checks", "report"]},
            "ui_acceptance": {"role": "Verify independently", "dispatch_acceptance": "review",
                              "shared_check_script": "checks/verify_surface.py",
                              "require_dispatch_check_scope": True, "require_checks": True,
                              "tools": ["run_checks", "report"]},
        },
    }, tmp_path, known_tools=set(tools))
    rt = Runtime(wf, FakeProvider([]), tmp_path / "run", workspace=workspace,
                 external_tools=tools, guard=Policy(root).check)
    monkeypatch.setattr(rt, "_submit", lambda child: None)
    try:
        lead = rt._create_worker("frontend_part", "Coordinate", parent=None, depth=0)
        assert [case["name"] for case in lead.dispatch_preflight["acceptance_cases"]] == list(names)
        if legacy_root:
            lead.dispatch_preflight.pop("acceptance_cases", None)
        spawn_spec, = [entry["function"] for entry in rt._tool_specs(wf.workers[lead.template], lead)
                       if entry["function"]["name"] == "dispatch"]
        assert "ui_acceptance 时，传 template 和 task" in spawn_spec["description"]
        item = spawn_spec["parameters"]["properties"]["children"]["items"]
        assert "省略此字段" in item["properties"]["acceptance_cases"]["description"]
        packet = {"template": "ui_acceptance", "task": "Run the original checks and verify the browser candidate"}
        reply = rt._execute_tool(lead, wf.workers[lead.template],
                                 {"name": "spawn", "arguments": json.dumps(packet)}, [])
        assert not reply.startswith("错误"), reply
        reviewer, = [worker for worker in rt.workers.values() if worker.parent_id == lead.id]
        assert reviewer.check_scope == lead.check_scope
        assert [case["name"] for case in reviewer.dispatch_preflight["acceptance_cases"]] == list(names)
        assert reviewer.dispatch_preflight["check_scope_baseline"] == lead.dispatch_preflight["check_scope_baseline"]
        assert case_report_problem(reviewer, {"verdict": "PASS"})
        (root / scripts[0]).write_text("print('unapproved change')", encoding="utf8")
        packet["task"] += " after a script changed"
        reply = rt._execute_tool(lead, wf.workers[lead.template],
                                 {"name": "spawn", "arguments": json.dumps(packet)}, [])
        assert "冻结基准已变化" in reply
    finally:
        rt.scheduler.shutdown()
        rt.log.close()


def test_build_owner_uses_frozen_phases_and_current_receipts(tmp_path):
    workflow = _workflow("heavy").select_part("delivery")
    workspace = RunWorkspace.at(tmp_path / "workspace")
    root = workspace.root
    (root / "runner.py").write_text("""
from pathlib import Path
import sys
stage = sys.argv[1]
with Path("executed.txt").open("a") as log:
    log.write(stage + "\\n")
if stage == "build":
    Path("bundle").write_bytes(Path("src").read_bytes())
elif stage == "package" and Path("mode").read_text() == "ready":
    Path("archive").write_bytes(Path("bundle").read_bytes())
elif stage == "test" and Path("fixture").read_text() != "good":
    sys.exit(2)
""", encoding="utf8")
    for name, data in {"mode": "blocked", "fixture": "bad", "archive": "stale"}.items():
        (root / name).write_text(data, encoding="utf8")
    stages = [("toolchain", [], [], []), ("build", ["toolchain"], ["src"], ["bundle"]),
              ("test", [], ["fixture"], []), ("package", ["build"], ["bundle", "mode"], ["archive"]),
              ("verify", ["package"], ["archive"], []), ("smoke", ["package"], ["archive"], [])]
    cases = [{"name": name, "setup": "Execute the " + name + " entry", "expected": name + " exits zero",
              "after": deps, "inputs": ["runner.py", *inputs], "outputs": outputs,
              "command": ["python", "runner.py", name]} for name, deps, inputs, outputs in stages]

    def call(tool, **args):
        return tool_chunks([(tool, args)])

    def run(stage):
        return call("bash", command=["python", "runner.py", stage])

    def write(path, content):
        return call("write_file", path=path, content=content)

    passed = call("report", verdict="PASS", summary="Sign the verified candidate")
    dispatch = {"template": "workbench", "task": "Build and verify the archive", "dedupe_key": "owner:build", "wait": True}
    script = TemplateResponder({
        workflow.entry: [call("spawn", **dispatch), call("spawn", **dispatch, acceptance_cases=cases[:-1]),
                         call("spawn", **dispatch, acceptance_cases=cases), passed],
        "workbench": [passed, run("other"), run("package"), run("toolchain"), run("build"), run("build"),
                      write("src", "first"), run("build"), run("build"), run("package"), run("package"),
                      write("mode", "ready"), run("package"), run("verify"), run("smoke"), run("test"),
                      run("test"), write("fixture", "good"), run("test"), write("src", "second"), passed,
                      run("verify"), run("build"), run("package"), run("verify"), run("smoke"), passed],
    })
    runtime = Runtime(workflow, FakeProvider(script), tmp_path / "run", workspace=workspace,
                      external_tools=build())
    try:
        owner = runtime.start("Deliver a checked archive")
        child, = [w for w in runtime.workers.values() if w.template == "workbench"]
        assert child.parent_id == owner.id
        assert child.report.verdict == "PASS"
        assert set(child.report.to_dict()["stage_receipts"]) == {step[0] for step in stages}
        assert [e["reason"] for e in runtime.log.query(type="spawn_rejected")] == ["acceptance_plan"] * 2
        assert (root / "executed.txt").read_text().splitlines() == [
            "toolchain", "build", "package", "package", "verify", "smoke", "test", "test",
            "build", "package", "verify", "smoke",
        ]
        assert (root / "archive").read_text() == "second"
        assert len(runtime.log.query(type="acceptance_case_reused")) == 1
        rejected = runtime.log.query(type="report_rejected", worker_id=child.id)
        assert [set(e["missing"]) for e in rejected] == [
            {s[0] for s in stages}, {"build", "package", "verify", "smoke"},
        ]
        state = child.execution_state()
        saved = copy.deepcopy(child.acceptance_receipts)
        child.acceptance_receipts = {}
        child.restore_execution_state(state)
        assert child.acceptance_receipts == saved
    finally:
        runtime.log.close()


@pytest.mark.parametrize("process_worker", [False, True])
@pytest.mark.parametrize("replace_portable", [False, True])
def test_registered_workbench_records_only_the_admitted_package_call(tmp_path, monkeypatch, process_worker,
                                                                     replace_portable):
    import hashlib
    import json

    from forchat import exec as exec_mod
    from forchat.command_result import current_accepted_package
    from forchat.policy import Policy
    from forchat.primitives import WorkflowDef
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    workspace = RunWorkspace.at(tmp_path / "workspace")
    root = workspace.root
    (root / ".gitignore").write_text("/bundle\n/portable.zip\n/archive\n", encoding="utf8")
    (root / "source.txt").write_bytes(b"fresh build input")
    (root / "runner.py").write_text(
        "import pathlib,sys\n"
        "name = sys.argv[1]\n"
        "src, dst = {'build': ('source.txt', 'bundle'), 'portable': ('bundle', 'portable.zip'), "
        "'package': ('portable.zip', 'archive')}[name]\n"
        f"if name == 'build' and {replace_portable!r}: pathlib.Path('portable.zip').write_bytes(b'old candidate')\n"
        "pathlib.Path(dst).write_bytes(pathlib.Path(src).read_bytes())\n", encoding="utf8",
    )
    initialize_snapshot_repository(root)
    factory = GitWorktreeFactory(root, root / ".worktrees")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "heavy", "entry": "delivery_lead", "limits": {"shared_workspace": True},
        "workers": {
            "delivery_lead": {"role": "Schedule the build", "tools": ["spawn", "report"], "can_spawn": ["workbench"]},
            "workbench": {"role": "Produce the package", "tools": ["bash", "report"],
                          "implementation_worktree": True, "dispatch_acceptance": "commands",
                          "owner_stages": {"owner:build": {"build": [], "portable": ["build"],
                                                          "package": ["build", "portable"]}}},
        },
    }, tmp_path, known_tools=set(tools))
    build_case = {"name": "build", "setup": "Build", "expected": "Fresh bundle",
                  "command": ["python", "runner.py", "build"], "inputs": ["runner.py", "source.txt"],
                  "outputs": ["bundle"]}
    portable_case = {"name": "portable", "setup": "Bundle", "expected": "Fresh portable ZIP",
                     "command": ["python", "runner.py", "portable"], "inputs": ["runner.py", "bundle"],
                     "outputs": ["portable.zip"], "after": ["build"]}
    package_case = {"name": "package", "setup": "Archive", "expected": "Fresh archive",
                    "command": ["python", "runner.py", "package"], "inputs": ["runner.py", "bundle", "portable.zip"],
                    "outputs": ["archive"], "after": ["build", "portable"]}
    request = {"template": "workbench", "task": "Produce the actual package", "dedupe_key": "owner:build",
               "acceptance_cases": [build_case, portable_case, package_case], "wait": True}
    package_call = {"command": package_case["command"]}
    passed = tool_chunks([("report", {"verdict": "PASS", "summary": "Done"})])
    child_script = [tool_chunks([("bash", args)]) for args in (
        package_call, {**package_call, "cwd": ".."}, {"command": build_case["command"]},
        {"command": portable_case["command"]}, package_call, package_call,
    )] + [passed]
    if process_worker:
        instructions = tmp_path / "child.json"
        instructions.write_text(json.dumps(child_script), encoding="utf8")
        monkeypatch.setenv("FORCHAT_CHILD_SCRIPT", str(instructions))
    responder = TemplateResponder({"delivery_lead": [tool_chunks([("spawn", request)]), passed], "workbench": child_script})
    runtime = Runtime(workflow, FakeProvider(responder), tmp_path / "run", workspace=workspace,
                      worktree_factory=factory, guard=Policy(root).check, external_tools=tools,
                      process_workers=process_worker, spawn_process=exec_mod.spawn)
    try:
        runtime.start("Prove the registered Workbench package path")
        child, = [worker for worker in runtime.workers.values() if worker.template == "workbench"]
        assert child.report.verdict == "PASS", child.report
        checkout = root / child.dispatch_preflight["slice_checkout"]
        expected = hashlib.sha256(b"fresh build input").hexdigest()
        event, = [e for e in runtime.log.query(type="command_observations") if e.get("accepted_command", {}).get("case") == "package"]
        context = event["accepted_command"]
        assert context["owner"] == "owner:build" and context["case"] == "package"
        assert context["checkout"] == str(checkout) and context["source_commit"] == factory.revision(checkout)
        assert context["inputs"]["bundle"] == expected and context["build_outputs"] == {"bundle": expected}
        assert context["build_source_commit"] == context["portable_source_commit"] == context["source_commit"]
        assert context["portable_outputs"] == {"portable.zip": expected}
        assert context["outputs"] == ["archive"] and len(context["build_receipt_sha256"]) == 64
        artifact, = [e for e in event["observations"] if e.get("path") == "archive"]
        assert artifact["before"] == {"state": "missing"} and artifact["after"]["sha256"] == expected
        signed, = [e for e in runtime.log.query(type="acceptance_case_passed") if e["case"] == "package"]
        assert signed["call_ts"] == event["call_ts"] and signed["exit_code"] == 0
        assert len(runtime.log.query(type="acceptance_case_blocked")) == 2
        assert len(runtime.log.query(type="acceptance_case_reused")) == 1
        assert current_accepted_package() is None
    finally:
        runtime.log.close()


def test_workbench_operator_registration_blocks_direct_or_stale_invocation(tmp_path):
    import json

    from forchat.installed_binding import pin_workbench_registration, register
    from forchat.workbench_packaging import run_workbench_package

    project, config, run, profile = [tmp_path / name for name in ("project", "host", "run", "profile")]
    project.mkdir()
    config.mkdir()
    run.mkdir()
    (config / "adapter.py").write_text("raise AssertionError('registration cannot authorize this direct import')\n", "utf8")
    (config / "extractor.exe").write_bytes(b"not executed by an unauthorized caller")
    path = config / "target.json"
    path.write_text(json.dumps({"project_id": "build-project", "workspace": str(project), "adapter": "adapter.py",
                                "exe": "app.exe", "database": "db.sqlite", "write_roots": ["src"],
                                "adapter_helpers": ["extractor.exe"], "workbench_package": {
                                    "command": ["node", "scripts/package.mjs"], "output": "release/app.exe",
                                    "portable_input": "release/app.zip", "extractor": "extractor.exe",
                                }}), encoding="utf8")
    args = {"command": ["node", "scripts/package.mjs"]}
    assert run_workbench_package(run, args) is None
    register(profile, path)
    pin_workbench_registration(run, (profile, "build-project"), project)
    assert run_workbench_package(run, {"command": ["node", "--version"]}) is None
    assert "只能由宿主签收" in run_workbench_package(run, args)
    (config / "extractor.exe").write_bytes(b"changed after the host pinned it")
    assert "辅助文件已更改" in run_workbench_package(run, args)


def test_negative_command_requires_exact_failure_and_keeps_positive_gate(tmp_path):
    from forchat.workflows.dispatch_acceptance import before_command, finish_command

    (tmp_path / "check.py").write_text("print('fixture')", encoding="utf8")
    worker = SimpleNamespace(id="w", scope=[], workspace_path=str(tmp_path), delivery=1,
                             acceptance_receipts={}, dispatch_preflight={})
    case = {"name": "fixture", "setup": "probe corrupt archive", "expected": "corruption detected",
            "command": ["python", "check.py"], "inputs": ["check.py"],
            "expected_exit": 1, "expected_diagnostic": "archive hash mismatch"}
    plan = prepare_cases({"acceptance_cases": [case]}, "commands", worker, None, tmp_path, None, [])
    worker.dispatch_preflight = plan
    recorded = []
    log = SimpleNamespace(append=lambda kind, **data: recorded.append((kind, data)))
    runtime = SimpleNamespace(guard=None, workspace=None, log=log)
    call = {"ts": 1.0, "tool_call_id": "probe"}
    for code, output in [(0, "archive hash mismatch"), (1, "license unavailable"),
                         (1, "archive hash mismatch")]:
        worker.acceptance_receipts.clear()
        pending, problem = before_command(runtime, worker, {"command": case["command"]})
        assert pending and not problem
        receipt = f"$ python check.py\ncwd={tmp_path}\nexit={code}\nstdout:\n{output}"
        finish_command(runtime, worker, pending, receipt, call)
        assert worker.acceptance_receipts["fixture"].get("ok", False) == (code == 1 and output == case["expected_diagnostic"])
    kind, evidence = recorded.pop()
    assert kind == "acceptance_case_passed" and evidence["exit_code"] == 1
    assert evidence["expected_exit"] == 1 and evidence["tool_call_id"] == "probe"
    assert [(kind, event["reason"], event["exit_code"]) for kind, event in recorded] == [
        ("acceptance_case_failed", "exit_mismatch", 0),
        ("acceptance_case_failed", "diagnostic_mismatch", 1),
    ]
    assert all(event["case"] == "fixture" and event["outputs"] == {} and event["inputs"].keys() == {"check.py"}
               and event["tool_call_id"] == "probe" and event["call_ts"] == 1.0 for _, event in recorded)
    with pytest.raises(ValueError, match="正例"):
        prepare_cases({"acceptance_cases": [case], "dedupe_key": "owner:build"}, "commands",
                      worker, None, tmp_path, None, [], owner_stages={"owner:build": {"fixture": []}})
