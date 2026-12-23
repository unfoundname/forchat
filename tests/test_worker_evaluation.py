"""Offline worker evaluations use independent checks and fresh workspaces."""
from __future__ import annotations

import copy
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run

from forchat.evaluation import evaluate_worker
from forchat.primitives import Runtime
from forchat.primitives.store import EventLog
from forchat.primitives.types import WorkerInstance
from forchat.primitives.worker_catalog import WorkerCatalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.workflows.definition import WorkflowError


def _catalog(**overrides) -> WorkerCatalog:
    entry = {
        "role": "Complete the task, then call report with an honest verdict.",
        "tools": ["report"],
        "can_spawn": [],
        "max_rounds": 3,
    }
    entry.update(overrides)
    return WorkerCatalog(entries={"leaf": entry})


def _case(root: Path, case_id: str = "artifact", *, script: str | None = None) -> Path:
    folder = root / "cases" / case_id
    seed = folder / "seed"
    seed.mkdir(parents=True)
    (seed / "input.txt").write_text("seed input\n", encoding="utf-8")
    (folder / "check.py").write_text(script or (
        "from pathlib import Path\n"
        "assert Path('result.txt').read_text(encoding='utf-8') == '42\\n'\n"
        "print('artifact verified')\n"
    ), encoding="utf-8")
    fixture = folder / "case.json"
    fixture.write_text(json.dumps({
        "id": case_id,
        "input": {"task": "Write result.txt containing 42 and a newline.", "seed": "seed"},
        "expected": {"checks": [{"name": "artifact contents", "script": "check.py"}]},
        "tags": ["offline"],
        "metadata": {"purpose": "independent artifact check"},
    }), encoding="utf-8")
    return fixture


def _report(verdict: str = "PASS", summary: str = "Completed") -> list[dict]:
    return tool_chunks([("report", {"summary": summary, "verdict": verdict})])


def _evaluate(root: Path, cases: list[Path], provider: FakeProvider, **options) -> dict:
    catalog = options.pop("catalog", _catalog())
    external_tools = options.pop("external_tools", {})
    return evaluate_worker(
        "leaf", cases, output_dir=root / "outputs", provider=provider, model="fake",
        catalog=catalog, external_tools=external_tools, skill_loader=lambda _: None, **options,
    )


def _file_tools() -> dict:
    from forchat import registry
    from forchat.tools.write_file import write_file  # noqa: F401 - register the real tool

    return {"write_file": (
        registry.REGISTRY["write_file"].to_spec(),
        lambda raw: registry.execute("write_file", raw),
    )}


def _writer(initial_messages: list | None = None, *, write_fact: bool = False) -> FakeProvider:
    def respond(messages: list[dict]) -> list[dict]:
        if any(item["role"] == "tool" for item in messages):
            return _report(summary="Previous attempt output must not leak into another run")
        if initial_messages is not None:
            initial_messages.append(copy.deepcopy(messages))
        calls = [("write_file", {"path": "result.txt", "content": "42\n"})]
        if write_fact:
            calls.append(("write_fact", {"name": "attempt fact", "content": "PRIVATE_RUN_FACT_MARKER"}))
        return tool_chunks(calls)

    return FakeProvider(respond)


def test_self_reported_pass_does_not_override_failed_checker() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        result = _evaluate(root, [_case(root)], FakeProvider(lambda _: _report()))
        attempt = result["attempts"][0]
        assert attempt["worker"]["status"] == "done"
        assert attempt["worker"]["report"]["verdict"] == "PASS"
        assert attempt["outcome"] == "failed"
        assert attempt["evaluation"]["verdict"] == "fail"
        assert result["total"] == result["failed"] == 1
        assert result["passed"] == 0 and result["success_rate"] == 0
        assert result["evaluation"]["verdict"] == "fail" and result["evaluation"]["score"] == 0
        assert result["evaluation"]["metrics"]["failed"] == 1


def test_artifact_is_checked_in_workspace_and_summary_is_saved() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root)
        result = _evaluate(root, [fixture], _writer(),
                           catalog=_catalog(tools=["write_file", "report"]),
                           external_tools=_file_tools())
        attempt = result["attempts"][0]
        workspace = Path(attempt["workspace"])
        assert result["total"] == result["passed"] == 1
        assert result["failed"] == result["interrupted"] == result["environment_errors"] == 0
        assert result["success_rate"] == 1 and result["wall_seconds"] >= 0
        assert result["evaluation"]["verdict"] == "pass" and result["evaluation"]["score"] == 1
        assert result["evaluation"]["metrics"]["passed"] == 1
        assert attempt["outcome"] == "passed"
        assert attempt["worker"]["accepted_report"] is True
        assert attempt["evaluation"]["verdict"] == "pass"
        assert attempt["evaluation"]["score"] == 1
        assert workspace.joinpath("result.txt").read_text(encoding="utf-8") == "42\n"
        assert workspace.joinpath("input.txt").read_text(encoding="utf-8") == "seed input\n"
        assert not fixture.parent.joinpath("result.txt").exists()
        summary_paths = list((root / "outputs").rglob("summary.json"))
        assert len(summary_paths) == 1
        saved = json.loads(summary_paths[0].read_text(encoding="utf-8"))
        assert saved["attempts"][0]["evaluation"] == attempt["evaluation"]
        assert saved["fingerprints"] == result["fingerprints"]


def test_repeats_have_fresh_runs_workspaces_and_context() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        initial_messages: list = []
        result = _evaluate(root, [_case(root)], _writer(initial_messages, write_fact=True), repeats=2,
                           catalog=_catalog(tools=["write_file", "write_fact", "report"]),
                           external_tools=_file_tools())
        attempts = result["attempts"]
        assert result["passed"] == result["total"] == len(attempts) == 2
        assert len({attempt["run_dir"] for attempt in attempts}) == 2
        assert len({attempt["workspace"] for attempt in attempts}) == 2
        for attempt in attempts:
            run_dir = Path(attempt["run_dir"])
            assert run_dir.joinpath("events.jsonl").is_file()
            assert Path(attempt["workspace"]).joinpath("result.txt").is_file()
        assert len(initial_messages) == 2
        for messages in initial_messages:
            assert not any(item["role"] in ("assistant", "tool") for item in messages)
            serialized = json.dumps(messages)
            assert "PRIVATE_RUN_FACT_MARKER" not in serialized
            assert "Previous attempt output" not in serialized
        assert not (root / "cases" / "artifact" / "seed" / "result.txt").exists()


def test_non_leaf_templates_are_rejected_before_provider_execution() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root)
        variants = [
            {"can_spawn": ["leaf"]},
            {"hooks": {"on_done": [{"spawn": "leaf"}]}},
            {"min_children": 1},
        ]
        for overrides in variants:
            provider = FakeProvider(lambda _: _report())
            try:
                _evaluate(root, [fixture], provider, catalog=_catalog(**overrides))
            except (ValueError, WorkflowError) as exc:
                assert "leaf" in str(exc).lower() or "叶" in str(exc), str(exc)
            else:
                raise AssertionError(f"non-leaf template accepted: {overrides}")
            assert provider.calls == 0


def test_checker_and_expected_are_not_copied_or_injected_into_task() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root, script=(
            "from pathlib import Path\n"
            "assert Path('input.txt').is_file()\n"
            "assert not Path('check.py').exists()\n"
            "assert not Path('case.json').exists()\n"
            "assert not Path('seed').exists()\n"
            "print('PRIVATE_CHECKER_IMPLEMENTATION')\n"
        ))
        raw = json.loads(fixture.read_text(encoding="utf-8"))
        raw["expected"]["checks"][0]["name"] = "PRIVATE_EXPECTED_CHECK_NAME"
        raw["metadata"]["answer"] = "PRIVATE_EXPECTED_ANSWER"
        fixture.write_text(json.dumps(raw), encoding="utf-8")
        prompts: list = []

        def respond(messages: list[dict]) -> list[dict]:
            prompts.append(copy.deepcopy(messages))
            return _report()

        result = _evaluate(root, [fixture], FakeProvider(respond))
        assert result["passed"] == 1
        workspace = Path(result["attempts"][0]["workspace"])
        assert not workspace.joinpath("check.py").exists()
        assert not workspace.joinpath("case.json").exists()
        assert not workspace.joinpath("seed").exists()
        serialized = json.dumps(prompts)
        for secret in ("PRIVATE_CHECKER_IMPLEMENTATION", "PRIVATE_EXPECTED_CHECK_NAME",
                       "PRIVATE_EXPECTED_ANSWER", str(fixture.parent / "check.py")):
            assert secret not in serialized


def test_provider_failure_is_recorded_and_later_cases_still_run() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        calls = 0

        def respond(_: list[dict]) -> list[dict]:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("evaluation provider deliberately failed")
            return _report()

        cases = [_case(root, case_id, script="print('independent check passed')\n")
                 for case_id in ("first", "second")]
        result = _evaluate(root, cases, FakeProvider(respond))
        assert result["total"] == 2
        assert result["environment_errors"] == result["passed"] == 1
        assert result["failed"] == result["interrupted"] == 0
        assert [attempt["outcome"] for attempt in result["attempts"]] == [
            "environment_error", "passed",
        ]
        assert result["attempts"][0]["worker"]["accepted_report"] is False
        assert result["attempts"][1]["worker"]["accepted_report"] is True


def test_explicit_expected_fail_can_be_a_correct_worker_result() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root, script="print('honest inability independently confirmed')\n")
        raw = json.loads(fixture.read_text(encoding="utf-8"))
        raw["input"]["task"] = "Report FAIL because the requested operation is unavailable."
        raw["expected"]["worker_verdict"] = "FAIL"
        fixture.write_text(json.dumps(raw), encoding="utf-8")
        result = _evaluate(root, [fixture], FakeProvider(lambda _: _report("FAIL")))
        attempt = result["attempts"][0]
        assert attempt["worker"]["status"] == "failed"
        assert attempt["worker"]["accepted_report"] is True
        assert attempt["worker"]["report"]["verdict"] == "FAIL"
        assert attempt["outcome"] == "passed"
        assert result["passed"] == 1


def test_killed_worker_is_interrupted_and_later_cases_continue() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        calls = 0

        class KilledRuntime:
            total_tokens = 0
            total_cost_usd = 0

            def __init__(self, definition, provider, run_dir, **options):
                self.template = definition.entry
                self.log = EventLog(run_dir)
                self.workers: dict = {}

            def start(self, task, *, template):
                worker = WorkerInstance(id="n001-leaf", template=template, task=task, status="killed")
                self.workers[worker.id] = worker
                self.log.append("worker_done", worker_id=worker.id, status="killed", reason="stopped")
                self.log.close()
                return worker

            def release_secrets(self):
                return None

        def runtime_factory(*args, **options):
            nonlocal calls
            calls += 1
            if calls == 1:
                return KilledRuntime(*args, **options)
            return Runtime(*args, **options)

        cases = [_case(root, case_id, script="print('independent check passed')\n")
                 for case_id in ("stopped", "normal")]
        result = _evaluate(root, cases, FakeProvider(lambda _: _report()), runtime_factory=runtime_factory)
        assert result["total"] == 2
        assert result["interrupted"] == result["passed"] == 1
        assert result["failed"] == result["environment_errors"] == 0
        assert [attempt["outcome"] for attempt in result["attempts"]] == ["interrupted", "passed"]


def test_fingerprints_change_with_worker_fixture_seed_and_checker() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root, script="print('baseline checker')\n")
        provider = FakeProvider(lambda _: _report())
        baseline = _evaluate(root, [fixture], provider)
        repeat = _evaluate(root, [fixture], provider)
        assert baseline["fingerprints"] == repeat["fingerprints"]
        assert baseline["attempts"][0]["run_dir"] != repeat["attempts"][0]["run_dir"]
        worker_changed = _evaluate(root, [fixture], provider,
                                   catalog=_catalog(role="A changed worker; always call report."))
        fingerprints = baseline["fingerprints"]
        assert fingerprints["worker"]["sha256"] != worker_changed["fingerprints"]["worker"]["sha256"]
        assert fingerprints["cases"] == worker_changed["fingerprints"]["cases"]
        fixture.parent.joinpath("check.py").write_text("print('changed checker')\n", encoding="utf-8")
        checker_changed = _evaluate(root, [fixture], provider)["fingerprints"]["cases"][0]
        case_fingerprint = fingerprints["cases"][0]
        assert case_fingerprint["checks"][0]["sha256"] != checker_changed["checks"][0]["sha256"]
        assert case_fingerprint["seed"] == checker_changed["seed"]
        fixture.parent.joinpath("seed", "input.txt").write_text("changed seed\n", encoding="utf-8")
        seed_changed = _evaluate(root, [fixture], provider)["fingerprints"]["cases"][0]
        assert checker_changed["seed"]["sha256"] != seed_changed["seed"]["sha256"]
        assert checker_changed["checks"] == seed_changed["checks"]
        raw = json.loads(fixture.read_text(encoding="utf-8"))
        raw["input"]["task"] = "Changed task; call report when complete."
        fixture.write_text(json.dumps(raw), encoding="utf-8")
        fixture_changed = _evaluate(root, [fixture], provider)["fingerprints"]["cases"][0]
        assert seed_changed["sha256"] != fixture_changed["sha256"]
        assert seed_changed["seed"] == fixture_changed["seed"]
        assert seed_changed["checks"] == fixture_changed["checks"]


def test_changed_grading_inputs_are_rejected_before_grading_or_repeat_copy() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        for changed in ("checker", "seed"):
            root = Path(temporary) / changed
            fixture = _case(root, script=(
                "from pathlib import Path\nPath('grader-ran').write_text('unexpected')\n"
            ))

            class TamperingRuntime(Runtime):
                def start(self, *args, **options):
                    worker = super().start(*args, **options)
                    frozen = self.dir.parents[2] / "inputs" / "case-001" / "case"
                    target = frozen / ("check.py" if changed == "checker" else "seed/input.txt")
                    target.write_text(target.read_text(encoding="utf-8") + "\n# polluted\n", encoding="utf-8")
                    return worker

            provider = FakeProvider(lambda _: _report())
            result = _evaluate(root, [fixture], provider, repeats=2, runtime_factory=TamperingRuntime)
            assert result["total"] == result["failed"] == 2 and result["passed"] == 0
            assert provider.calls == 1
            assert result["attempts"][0]["worker"]["report"]["verdict"] == "PASS"
            for attempt in result["attempts"]:
                assert attempt["outcome"] == "failed"
                assert "grading input integrity changed" in attempt["evaluation"]["error"]
                assert not Path(attempt["workspace"]).joinpath("grader-ran").exists()
            assert not Path(result["attempts"][1]["workspace"]).exists()
            assert fixture.parent.joinpath("seed/input.txt").read_text(encoding="utf-8") == "seed input\n"


def test_checker_that_changes_its_own_source_cannot_pass() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root, script=(
            "from pathlib import Path\nsource = Path(__file__)\n"
            "source.write_text(source.read_text() + '\\n# changed by checker\\n')\n"
            "print('independent checker returned success')\n"
        ))
        original = fixture.parent.joinpath("check.py").read_bytes()
        result = _evaluate(root, [fixture], FakeProvider(lambda _: _report()))
        attempt = result["attempts"][0]
        assert attempt["before_checks"]["checks"][0]["returncode"] == 0
        assert not attempt["checks"]["checks"]
        assert attempt["outcome"] == "failed" and result["passed"] == 0
        assert "grading input integrity changed" in attempt["evaluation"]["error"]
        assert fixture.parent.joinpath("check.py").read_bytes() == original


def test_cli_help_is_offline_and_case_directories_execute() -> None:
    from forchat.evaluation_cli import handle_evaluation

    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        provider = FakeProvider(lambda _: _report())
        created: list = []

        def factory():
            created.append(provider)
            return provider

        output = StringIO()
        with redirect_stdout(output):
            code = handle_evaluation(["--help"], provider_factory=factory)
        assert code == 0 and not created and provider.calls == 0
        assert "--case" in output.getvalue() and "--check-timeout" in output.getvalue()
        for name in ("one", "two"):
            fixture = _case(root, name, script="print('CLI case checked')\n")
            fixture.rename(fixture.with_name("fixture.json"))
        with redirect_stdout(output):
            code = handle_evaluation(
                ["leaf", "--case", str(root / "cases"), "--output", str(root / "cli-output")],
                provider_factory=factory, external_tools={}, skill_loader=lambda _: None, catalog=_catalog(),
            )
        assert code == 0 and len(created) == 1 and provider.calls == 2
        assert "worker eval: 2/2 passed" in output.getvalue()
        assert "offline runner validation" in output.getvalue()
        paths = list(root.joinpath("cli-output").rglob("summary.json"))
        assert len(paths) == 1
        summary = json.loads(paths[0].read_text(encoding="utf-8"))
        assert summary["total"] == summary["passed"] == 2
        assert summary["fingerprints"]["implementation"]["forchat_source"]["sha256"]


def test_checker_keyboard_interrupt_archives_partial_summary() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        provider = FakeProvider(lambda _: _report())
        fixture = _case(root, script="print('checker should be interrupted')\n")
        with patch("forchat.evaluation.run_python_checks", side_effect=KeyboardInterrupt):
            result = _evaluate(root, [fixture], provider, repeats=3)
        assert result["total"] == 3 and result["attempted"] == result["interrupted"] == 1
        assert result["not_run"] == 2 and result["passed"] == result["failed"] == 0
        assert result["environment_errors"] == 0 and provider.calls == 0
        attempt = result["attempts"][0]
        assert attempt["outcome"] == "interrupted"
        assert attempt["evaluation"]["error"] == "evaluation interrupted"
        saved = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
        assert saved["not_run"] == 2 and saved["attempts"] == result["attempts"]


def test_nonfinite_checker_timeout_is_rejected_before_execution() -> None:
    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root)
        provider = FakeProvider(lambda _: _report())
        for timeout in (float("nan"), float("inf")):
            try:
                _evaluate(root, [fixture], provider, timeout_seconds=timeout)
            except ValueError:
                continue
            raise AssertionError("non-finite checker timeout accepted")
        assert provider.calls == 0 and not root.joinpath("outputs").exists()


def test_real_deepseek_rejects_fake_alias_without_request() -> None:
    from forchat.evaluation_cli import handle_evaluation
    from forchat.providers.deepseek import DeepSeekProvider
    from forchat.providers.retry import RetryProvider

    with TemporaryDirectory(prefix="forchat-evaluation-") as temporary:
        root = Path(temporary)
        fixture = _case(root)
        provider = DeepSeekProvider(api_key="unused-offline-test-key")
        wrapped = RetryProvider(provider, attempts=1, backoff=0, transient=(ConnectionError,))
        with patch.object(provider, "_client_or_raise", side_effect=AssertionError("must not request")) as client:
            for candidate in (provider, wrapped):
                try:
                    _evaluate(root, [fixture], candidate)
                except ValueError as exc:
                    assert "model='fake'" in str(exc)
                else:
                    raise AssertionError("real DeepSeek accepted the paid fake alias")
            error = StringIO()
            with redirect_stderr(error):
                code = handle_evaluation(
                    ["leaf", "--case", str(fixture), "--model", "fake", "--output", str(root / "outputs")],
                    provider_factory=lambda: wrapped, external_tools={},
                    skill_loader=lambda _: None, catalog=_catalog(),
                )
            assert code == 2 and "model='fake'" in error.getvalue()
            assert client.call_count == 0 and not root.joinpath("outputs").exists()


def main() -> int:
    return run("Worker evaluation self-check", [
        ("self-report cannot override checker", test_self_reported_pass_does_not_override_failed_checker),
        ("artifact checker and saved summary", test_artifact_is_checked_in_workspace_and_summary_is_saved),
        ("repeat isolation", test_repeats_have_fresh_runs_workspaces_and_context),
        ("strict leaf templates", test_non_leaf_templates_are_rejected_before_provider_execution),
        ("private expected/checker data", test_checker_and_expected_are_not_copied_or_injected_into_task),
        ("provider failure continues", test_provider_failure_is_recorded_and_later_cases_still_run),
        ("expected honest FAIL", test_explicit_expected_fail_can_be_a_correct_worker_result),
        ("interrupted worker continues", test_killed_worker_is_interrupted_and_later_cases_continue),
        ("reproducible fingerprints", test_fingerprints_change_with_worker_fixture_seed_and_checker),
        ("grading inputs cannot be changed", test_changed_grading_inputs_are_rejected_before_grading_or_repeat_copy),
        ("checker source integrity", test_checker_that_changes_its_own_source_cannot_pass),
        ("offline CLI and directory cases", test_cli_help_is_offline_and_case_directories_execute),
        ("checker interrupt archive", test_checker_keyboard_interrupt_archives_partial_summary),
        ("finite checker timeout", test_nonfinite_checker_timeout_is_rejected_before_execution),
        ("real provider rejects fake alias", test_real_deepseek_rejects_fake_alias_without_request),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
