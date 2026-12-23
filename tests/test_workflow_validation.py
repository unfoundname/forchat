"""Workflow validation gates integration on independent worker checks."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_worker_evaluation as fixtures

from forchat.providers import FakeProvider, tool_chunks


def test_workflow_validation_stops_on_worker_failure_and_compares_repair() -> None:
    from forchat.workflow_validation import validate_workflow

    with TemporaryDirectory(prefix="forchat-validation-") as temporary:
        root = Path(temporary)
        (root / "workflow.package.json").write_text(json.dumps({
            "schema_version": "1", "id": "unit-first", "name": "unit-first",
            "version": "1", "entry": "workflow.json",
        }), encoding="utf-8")
        (root / "workflow.json").write_text(json.dumps({
            "name": "unit-first", "entry": "root", "limits": {"shared_workspace": True},
            "workers": {
                "root": {"role": "coordinate", "tools": ["spawn", "report"], "can_spawn": ["leaf"]},
                "leaf": {"role": "write", "tools": ["write_file", "report"]},
            },
        }), encoding="utf-8")
        unit, team = fixtures._case(root, "unit"), fixtures._case(root, "team")
        plan = root / "validation-plan.json"
        plan.write_text(json.dumps({"workers": {"leaf": [str(unit)]}, "integration": [str(team)]}),
                        encoding="utf-8")
        visited = []

        def evaluate(*, repair, baseline=None):
            def respond(messages):
                if "模板 root" in messages[0]["content"]:
                    if not any(message["role"] == "tool" for message in messages):
                        visited.append("integration")
                        return tool_chunks([("spawn", {"template": "leaf", "task": "write", "wait": True})])
                    return fixtures._report()
                if repair and not any(message["role"] == "tool" for message in messages):
                    return tool_chunks([("write_file", {"path": "result.txt", "content": "42\n"})])
                return fixtures._report()

            return validate_workflow(root, plan, output=root / "results",
                                     provider=FakeProvider(respond), model="fake",
                                     external_tools=fixtures._file_tools(), skill_loader=lambda _: None,
                                     baseline=baseline)

        before = evaluate(repair=False)
        assert before["status"] == "worker_failed" and not visited
        assert before["workers"]["leaf"]["attempts"][0]["change"]["status"] == "unchanged"
        after = evaluate(repair=True, baseline=before)
        assert after["status"] == "passed" and visited == ["integration"]
        attempt = after["workers"]["leaf"]["attempts"][0]
        assert attempt["change"]["improved"] == ["artifact contents"]
        unchanged = evaluate(repair=True, baseline=after)
        assert unchanged["status"] == "no_progress"
        unit.with_name("check.py").write_text("print('changed checker')", encoding="utf-8")
        try:
            evaluate(repair=True, baseline=after)
        except ValueError as exc:
            assert "same workflow identity and frozen validation cases" in str(exc)
        else:
            raise AssertionError("a changed checker cannot be used to compare the repair")


def test_runtime_round_budget_can_fail_an_accepted_worker() -> None:
    with TemporaryDirectory(prefix="forchat-runtime-check-") as temporary:
        root = Path(temporary)
        fixture = fixtures._case(root)
        config = json.loads(fixture.read_text(encoding="utf-8"))
        config["expected"]["runtime_limits"] = {"rounds": 1, "compactions": 0}
        fixture.write_text(json.dumps(config), encoding="utf-8")
        summary = fixtures._evaluate(root, [fixture], fixtures._writer(),
                                     catalog=fixtures._catalog(tools=["write_file", "report"]),
                                     external_tools=fixtures._file_tools())
        attempt = summary["attempts"][0]
        assert attempt["worker"]["accepted_report"] and attempt["checks"]["status"] == "pass"
        assert summary["failed"] == 1
        assert next(row for row in attempt["runtime_checks"] if row["name"] == "runtime.rounds") == {
            "name": "runtime.rounds", "status": "fail", "limit": 1, "observed": 2,
        }


def test_integration_requires_accepted_report_from_the_root(tmp_path):
    from forchat.evaluation import evaluate_definition
    from forchat.primitives import WorkflowDef

    case = fixtures._case(tmp_path)
    config = json.loads(case.read_text(encoding="utf-8"))
    config["expected"]["worker_verdict"] = "FAIL"
    case.write_text(json.dumps(config), encoding="utf-8")
    tools = fixtures._file_tools()
    flow = WorkflowDef.from_dict({
        "name": "root-report", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate and report", "tools": ["spawn", "report"], "can_spawn": ["leaf"]},
            "leaf": {"role": "write and report", "tools": ["write_file", "report"]},
        },
    }, base_dir=tmp_path, known_tools=set(tools))

    def respond(messages):
        if "模板 leaf" in messages[0]["content"]:
            return tool_chunks([
                ("write_file", {"path": "result.txt", "content": "42\n"}),
                ("report", {"verdict": "PASS", "summary": "Artifact produced"}),
            ])
        if not any(item["role"] == "tool" for item in messages):
            return tool_chunks([("spawn", {"template": "leaf", "task": "write", "wait": True})])
        return [{"choices": [{"delta": {"content": "The team is blocked."}, "finish_reason": "stop"}]}]

    result = evaluate_definition(
        flow, [case], subject="team", reference="root-report", output_dir=tmp_path / "output",
        provider=FakeProvider(respond), model="fake", external_tools=tools, skill_loader=lambda _: None,
    )
    attempt = result["attempts"][0]
    assert attempt["checks"]["status"] == "pass"
    assert attempt["worker"]["end_reason"] == "stop"
    assert attempt["worker"]["report"]["verdict"] == "FAIL"
    assert not attempt["worker"]["accepted_report"]
    assert result["failed"] == 1


def test_generated_package_runs_unit_and_team_with_same_checker() -> None:
    from forchat.evaluation_cli import handle_evaluation
    from forchat.scaffold import init_project
    from forchat.workflow_validation import validate_workflow

    with TemporaryDirectory(prefix="forchat-authoring-") as temporary:
        root = Path(temporary)
        package = root / "draft"
        init_project(package)
        provider = FakeProvider(lambda _: tool_chunks([
            ("write_file", {"path": "result.txt", "content": "hello\n"}),
            ("report", {"verdict": "PASS", "summary": "artifact created"}),
        ]))
        result = validate_workflow(package, package / "validation.plan.json",
                                   output=root / "results", provider=provider, model="fake",
                                   external_tools=fixtures._file_tools(), skill_loader=lambda _: None)
        assert result["status"] == "passed" and provider.calls == 2
        for stage in (result["workers"]["root"], result["integration"]):
            assert stage["attempts"][0]["change"]["improved"] == ["hello artifact"]
        code = handle_evaluation(
            ["root", "--workflow", str(package / "workflow.json"), "--case",
             str(package / "cases/hello"), "--output", str(root / "cli")],
            provider_factory=lambda: provider, external_tools=fixtures._file_tools(),
            skill_loader=lambda _: None,
        )
        assert code == 0 and provider.calls == 3
