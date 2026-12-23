"""Only workflow-owned, fully matched check receipts can survive sibling writes."""
from __future__ import annotations

import sys

import pytest

from forchat import subproc
from forchat.check_specs import DEFAULT_CHECK_TIMEOUT
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.check_receipt import published_check_receipt_view
from forchat.primitives.run_delivery import RunDeliveryProjection
from forchat.primitives.worker_events import project_worker_events
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build


def scenario(base, change, *, scoped=True, check_override=None, include_receipt=False, hygiene=False,
             check_modifies=None):
    ws = RunWorkspace.at(base / "workspace")
    candidates = ["candidate.txt", "candidate-extra.txt"]
    references = ["reference.txt", "reference-extra.txt"]
    for path in candidates + references:
        (ws.root / path).write_text("ready", encoding="utf-8")
    check_script = (
        "from pathlib import Path\n"
        f"assert all(Path(name).is_file() for name in {candidates + references!r})\n"
    )
    if check_modifies:
        check_script += f"Path({check_modifies!r}).write_text('changed during check', encoding='utf-8')\n"
    (ws.root / "verify.py").write_text(check_script, encoding="utf-8")
    (ws.root / "other.py").write_text(check_script, encoding="utf-8")
    if hygiene:
        initialized = subproc.run(["git", "init", "--quiet", "--template="], cwd=ws.root, timeout=10)
        assert initialized.returncode == 0, initialized.stderr
    tools = build()
    scope = {
        "checks": [{"script": "verify.py"}],
        "candidate_files": candidates,
        "baseline_files": references,
    }
    definition = WorkflowDef.from_dict({
        "name": "scoped-check-receipt", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "validate", "tools": ["spawn", "run_checks", "report", *(["repo_hygiene"] if hygiene else [])],
                     "can_spawn": ["writer"], "require_hygiene": hygiene,
                     "require_checks": True, **({"check_scope": scope} if scoped else {})},
            "writer": {"role": "write a file", "tools": ["write_file", "bash", "report"]},
        },
    }, base_dir=base, known_tools=set(tools))
    command = ("write_file", {"path": change, "content": "updated"})
    if change in ("inspect-command", "modify-command"):
        script = ("print('inspect candidate')" if change == "inspect-command"
                  else "from pathlib import Path; Path('candidate.txt').write_text('updated')")
        command = ("bash", {"command": [sys.executable, "-c", script]})
    def report(verdict, **fields):
        return tool_chunks([("report", {"verdict": verdict, "summary": verdict, **fields})])
    check_arguments = ({} if scoped else scope) if check_override is None else check_override
    root_turns = [tool_chunks([("run_checks", check_arguments)])]
    if hygiene:
        root_turns.append(tool_chunks([("repo_hygiene", {})]))
    if change not in {"external", "none"}:
        root_turns.append(tool_chunks([("spawn", {"template": "writer", "task": "write once", "wait": True})]))
    verdict = "FAIL" if include_receipt and not hygiene else "PASS"
    first_report = report(verdict, include_check_receipt=include_receipt)
    if hygiene:
        root_turns.extend([first_report, tool_chunks([("repo_hygiene", {})])])
    root_turns.extend([first_report, report("FAIL")])
    scripted = TemplateResponder({
        "root": root_turns,
        "writer": [tool_chunks([command]), report("PASS")],
    })
    def respond(messages):
        result = scripted(messages)
        if change == "external" and result is root_turns[1]:
            (ws.root / "candidate.txt").write_text("outside a logged tool", encoding="utf-8")
        return result
    runtime = Runtime(definition, FakeProvider(respond), base / "run", workspace=ws,
                      external_tools=tools, guard=Policy(ws.root).check)
    root = runtime.start("Submit the passing check for the final candidate")
    return root, runtime


@pytest.mark.parametrize("change", ["unrelated.txt", "inspect-command"])
def test_unchanged_dependencies_keep_trusted_receipt(tmp_path, change):
    root, runtime = scenario(tmp_path, change)
    assert root.status == "done"
    assert not any(e["type"] == "report_rejected" for e in runtime.log.read())


def test_hygiene_invalidation_preserves_signed_check_in_history_and_restore(tmp_path):
    root, runtime = scenario(tmp_path, "unrelated.txt", hygiene=True, include_receipt=True)
    events = runtime.log.read()
    assert root.report.verdict == "PASS"
    assert [event["reason"] for event in events if event["type"] == "report_rejected"] == ["hygiene"]
    assert sum(event["type"] == "checks_result" for event in events) == 1
    assert published_check_receipt_view(root) == root.report.check_receipt

    projection = RunDeliveryProjection()
    for event in events:
        projection.apply(event)
    checks = projection.result(project_worker_events(events), runtime.dir)["checks"]
    assert [row["status"] for row in checks] == ["signed"]

    restored = Runtime(runtime.wf, FakeProvider([]), runtime.dir, workspace=runtime.workspace,
                       external_tools=runtime.external, guard=runtime.guard)
    assert published_check_receipt_view(restored.workers[root.id]) == root.report.check_receipt


@pytest.mark.parametrize("change", ["candidate.txt", "reference.txt", "verify.py", "modify-command", "external"])
def test_changed_dependencies_require_recheck(tmp_path, change):
    root, runtime = scenario(tmp_path, change)
    assert root.report.verdict == "FAIL"
    assert any(e["type"] == "report_rejected" and e["reason"] == "checks" for e in runtime.log.read())


@pytest.mark.parametrize("override", [
    {"checks": [{"script": "other.py"}]},
    {"checks": [{"script": "verify.py", "cwd": "different"}]},
    {"checks": [{"script": "verify.py", "args": ["different"]}]},
    {"candidate_files": ["other.py"]},
    {"baseline_files": []},
    {"timeout_seconds": DEFAULT_CHECK_TIMEOUT + 1},
])
def test_worker_cannot_execute_a_different_scope(tmp_path, override):
    root, runtime = scenario(tmp_path, "none", check_override=override)
    events = runtime.log.read()
    assert root.report.verdict == "FAIL"
    assert any(e["type"] == "tool_rejected" and e["reason"] == "check_scope" for e in events)
    assert not any(e["type"] == "checks_result" for e in events)


def test_scoped_check_accepts_explicit_matching_arguments(tmp_path):
    root, _ = scenario(tmp_path, "none", check_override={
        "checks": [{"name": "Legacy title", "script": "./verify.py", "cwd": ".", "args": []}],
        "candidate_files": ["candidate-extra.txt", "candidate.txt"],
        "baseline_files": ["reference-extra.txt", "reference.txt"],
        "timeout_seconds": DEFAULT_CHECK_TIMEOUT,
    }, include_receipt=True)
    assert root.report.check_receipt["checks"] == [{"script": "verify.py"}]
    assert root.check_receipt.timeout == DEFAULT_CHECK_TIMEOUT


def test_partial_report_can_include_current_receipt(tmp_path):
    root, runtime = scenario(tmp_path, "unrelated.txt", include_receipt=True)
    assert root.report.verdict == "FAIL"
    report = root.report.to_dict()
    assert report["check_receipt"]["delivery"] == root.delivery == 1
    assert set(report["check_receipt"]["candidate_files"]) == {"candidate.txt", "candidate-extra.txt"}
    assert not any(e["type"] == "report_rejected" for e in runtime.log.read())


@pytest.mark.parametrize(("change", "scoped"), [("candidate.txt", True), ("external", True), ("none", False)])
def test_partial_report_requires_a_current_scoped_receipt(tmp_path, change, scoped):
    root, runtime = scenario(tmp_path, change, scoped=scoped, include_receipt=True)
    assert root.report.verdict == "FAIL" and "check_receipt" not in root.report.to_dict()
    assert any(e["type"] == "report_rejected" and e["reason"] == "checks" for e in runtime.log.read())


def test_no_workflow_scope_still_invalidates_unrelated_write(tmp_path):
    root, _ = scenario(tmp_path, "unrelated.txt", scoped=False)
    assert root.report.verdict == "FAIL"


@pytest.mark.parametrize("sibling_check", [False, True])
def test_hygiene_pass_expires_after_a_checker_can_modify_the_repo(tmp_path, sibling_check):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    init = subproc.run(["git", "init", "--quiet", "--template="], cwd=workspace.root, timeout=10)
    assert init.returncode == 0, init.stderr
    (workspace.root / "verify.py").write_text(
        "from pathlib import Path\nPath('.env.local').write_text('FIXTURE_ONLY=1', encoding='utf-8')\n",
        encoding="utf-8",
    )
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "check-hygiene", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "guard the checked repo", "require_hygiene": True, "can_spawn": ["sibling"],
                     "tools": ["repo_hygiene", "run_checks", "spawn", "report"]},
            "sibling": {"role": "run the checker", "tools": ["run_checks", "report"]},
        },
    }, tmp_path, known_tools=set(tools))
    submit = ("report", {"verdict": "PASS", "summary": "Repository hygiene checked"})
    check = ("run_checks", {"checks": [{"script": "verify.py"}]})
    spawn = ("spawn", {"template": "sibling", "task": "Verify the candidate", "wait": True})
    root_turns = [tool_chunks([call]) for call in [
        ("repo_hygiene", {}), spawn if sibling_check else check, submit,
        ("repo_hygiene", {}), submit, ("report", {"verdict": "FAIL", "summary": "Hygiene failed"}),
    ]]
    provider = FakeProvider(TemplateResponder({
        "root": root_turns, "sibling": [tool_chunks([check, ("report", {"verdict": "PASS", "summary": "Checked"})])],
    }))
    runtime = Runtime(definition, provider, tmp_path / "run", workspace=workspace, external_tools=tools,
                      guard=Policy(workspace.root).check)
    try:
        root = runtime.start("Verify repository hygiene through delivery")
        assert root.report.verdict == "FAIL"
        assert [row["passed"] for row in runtime.log.query(type="hygiene_result")] == [True, False]
        assert [row["reason"] for row in runtime.log.query(type="report_rejected")] == ["hygiene", "hygiene"]
    finally:
        runtime.log.close()


@pytest.mark.parametrize("changed", [None, "reference.txt", "verify.py"])
def test_unscoped_report_requires_a_stable_check_baseline(tmp_path, changed):
    check = {"checks": [{"script": "verify.py"}]}
    if changed == "reference.txt":
        check["baseline_files"] = [changed]
    worker, runtime = scenario(tmp_path, "none", scoped=False, check_override=check, check_modifies=changed)
    try:
        checked, = runtime.log.query(type="checks_result", worker_id=worker.id)
        rejected = runtime.log.query(type="report_rejected", worker_id=worker.id)
        assert checked["passed"] is (changed is None)
        if changed is None:
            assert worker.report.verdict == "PASS" and not rejected
        else:
            assert worker.report.verdict == "FAIL" and rejected[0]["reason"] == "checks"
            result, = (event["result"] for event in runtime.log.iter_events("tools")
                       if event["type"] == "tool_result" and event.get("tool") == "run_checks")
            assert "基准" in result and "发生变化" in result and "@@CHECK_EVIDENCE" not in result
    finally:
        runtime.log.close()


def test_report_schema_follows_the_effective_instance_check_scope():
    from types import SimpleNamespace

    from forchat.primitives import WorkerInstance, WorkerTemplate
    from forchat.workflows.runtime_tool_specs import ToolSpecsMixin

    check_schema = {"function": {"name": "run_checks", "parameters": {
        "properties": {"checks": {"type": "array"}}, "required": ["checks"],
    }}}
    runtime = SimpleNamespace(external={"run_checks": (check_schema, None)}, state={})
    template = WorkerTemplate("reviewer", role="review", tools=["report", "run_checks"])

    def properties(tool, worker=None):
        specs = ToolSpecsMixin._tool_specs(runtime, template, worker)
        return next(spec["function"]["parameters"]["properties"]
                    for spec in specs if spec["function"]["name"] == tool)

    assert "include_check_receipt" not in properties("report")
    scoped = WorkerInstance("scoped", "reviewer", "review one file", check_scope={
        "checks": [{"script": "verify.py"}], "candidate_files": ["result.txt"],
    })
    unscoped = WorkerInstance("unscoped", "reviewer", "review a note")
    assert "include_check_receipt" in properties("report", scoped)
    assert properties("run_checks", scoped) == {}
    assert "include_check_receipt" not in properties("report", unscoped)
    open_checks = properties("run_checks", unscoped)["checks"]
    assert open_checks["minItems"] == 1 and open_checks["items"]["required"] == ["script"]
    assert "include_check_receipt" in properties("report", scoped)
    template.check_scope = scoped.check_scope
    assert "include_check_receipt" in properties("report")
    assert properties("run_checks") == {}


@pytest.mark.parametrize("parameters", [None, {}], ids=["omitted", "empty"])
def test_coordinator_adds_slice_exclusions_without_mutating_external_check_schema(parameters):
    from types import SimpleNamespace

    from forchat.primitives import WorkerTemplate
    from forchat.workflows.runtime_tool_specs import ToolSpecsMixin

    function = {"name": "run_checks"}
    if parameters is not None:
        function["parameters"] = parameters
    external = {"type": "function", "function": function}
    runtime = SimpleNamespace(external={"run_checks": (external, None)}, worktree_factory=object())
    lead = WorkerTemplate("lead", role="Coordinate", tools=["run_checks"], can_spawn=["child"])
    specs = ToolSpecsMixin._tool_specs(runtime, lead)
    schema, = [spec["function"]["parameters"] for spec in specs
               if spec["function"]["name"] == "run_checks"]
    assert schema["type"] == "object"
    assert schema["properties"]["slice_exclusions"]["type"] == "array"
    assert function.get("parameters") == parameters


def test_scoped_report_schema_requires_frozen_results_only_for_pass():
    from types import SimpleNamespace

    from forchat.primitives import WorkerInstance, WorkerTemplate
    from forchat.providers.deepseek import DeepSeekProvider
    from forchat.workflows.runtime_tool_specs import ToolSpecsMixin

    runtime = SimpleNamespace(external={}, worktree_factory=object())
    template = WorkerTemplate("reviewer", role="Review", tools=["report"])
    worker = WorkerInstance("reviewer", "reviewer", "Check", parent_id="lead",
                            check_scope={"checks": [{"script": "check.py"}], "candidate_files": ["view.tsx"]},
                            dispatch_preflight={"acceptance_cases": [{"name": "启动"}, {"name": "搜索"}]})

    def report_spec(tpl=template, current=worker):
        return next(tool for tool in ToolSpecsMixin._tool_specs(runtime, tpl, current)
                    if tool["function"]["name"] == "report")

    spec = report_spec()
    body = spec["function"]["parameters"]
    assert body["required"] == ["summary", "verdict"]
    assert body["properties"]["case_results"]["required"] == ["启动", "搜索"]
    assert "include_check_receipt" in body["properties"]
    assert "review_commit" not in body["properties"]
    assert "source_commit" not in body["properties"]
    assert body["oneOf"] == [
        {"properties": {"verdict": {"enum": ["PASS"]}}, "required": ["summary", "verdict", "case_results"]},
        {"properties": {"verdict": {"enum": ["FAIL"]}}, "required": ["summary", "verdict"]},
    ]

    posted = {}

    def create(**kwargs):
        posted.update(kwargs)
        return []

    provider = DeepSeekProvider(api_key="local-test")
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    list(provider.stream("deepseek-flash", [], [spec]))
    assert posted["tools"] == [spec]

    worker.report_draft = {"reason": "artifact_reference"}
    correction = report_spec()["function"]["parameters"]
    assert correction == body

    writer = WorkerTemplate("writer", role="Deliver", tools=["report", "edit_file"])
    writer_worker = WorkerInstance("writer", "writer", "Implement", parent_id="lead")
    handoff = report_spec(writer, writer_worker)["function"]["parameters"]["properties"]
    assert "已完成独验" in handoff["review_commit"]["description"]
    assert "source_commit" not in handoff
    writer_worker.dispatch_preflight = {"slice_checkout": ".worktrees/writer"}
    bound = report_spec(writer, writer_worker)["function"]["parameters"]["properties"]
    assert "slice_revision" in bound["source_commit"]["description"]
    writer_worker.parent_id = None
    assert "review_commit" not in report_spec(writer, writer_worker)["function"]["parameters"]["properties"]


@pytest.mark.parametrize(("enabled", "check_scope"), [
    (False, {"checks": [{"script": "verify.py"}], "candidate_files": ["candidate.txt"]}),
    (True, {"checks": [{"script": "verify.py"}], "candidate_files": []}),
    (True, {"checks": [{"script": "verify.py", "args": ""}], "candidate_files": ["candidate.txt"]}),
    (True, {"checks": [{"script": "verify.py"}], "candidate_files": ["*.txt"]}),
])
def test_workflow_rejects_an_incomplete_check_scope(tmp_path, enabled, check_scope):
    from forchat.primitives import WorkflowError

    with pytest.raises(WorkflowError, match="check_scope"):
        WorkflowDef.from_dict({
            "name": "invalid-scope", "entry": "root", "workers": {"root": {
                "role": "check", "require_checks": enabled, "tools": ["run_checks", "report"],
                "check_scope": check_scope,
            }},
        }, base_dir=tmp_path, known_tools={"run_checks"})


def test_repeating_identical_scope_in_the_original_envelope_is_idempotent(tmp_path):
    same = {"checks": [{"script": "verify.py"}],
            "candidate_files": ["candidate.txt", "candidate-extra.txt"],
            "baseline_files": ["reference.txt", "reference-extra.txt"]}
    root, _ = scenario(tmp_path, "none", check_override={"check_scope": same, "timeout_seconds": DEFAULT_CHECK_TIMEOUT})
    assert root.check_receipt and root.report.verdict == "PASS"
