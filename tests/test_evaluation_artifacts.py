"""Read-only workers can deliver independently checked run artifacts."""
import json
import runpy
from hashlib import sha256
from pathlib import Path

import pytest
from test_worker_evaluation import _case, _catalog, _evaluate, _file_tools

from forchat.evaluation import evaluate_worker
from forchat.evaluation_artifacts import run_case_checks, verified_artifacts
from forchat.evaluation_cases import load_case
from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider, tool_chunks


def test_delivery_checks_surface_report_paths_and_rejected_calls(tmp_path):
    case = _case(tmp_path)
    raw = json.loads(case.read_text(encoding="utf-8"))
    raw["expected"].update(report_artifacts=["result.txt"], tool_call_limits={"write_file": 1})
    case.write_text(json.dumps(raw), encoding="utf-8")
    write = ("write_file", {"path": "result.txt", "content": "42\n"})
    denied = ("write_file", {"path": "other.txt", "content": "must be denied"})

    def run(calls, paths, baseline=None):
        report = ("report", {"verdict": "PASS", "summary": "Delivered", "artifacts": paths})
        provider = FakeProvider([tool_chunks([*calls, report])])
        return _evaluate(tmp_path, [case], provider, catalog=_catalog(tools=["write_file", "report"]),
                         external_tools=_file_tools(), baseline=baseline,
                         guard=lambda name, args, scope: "case output denied"
                         if name == "write_file" and json.loads(args)["path"] == "other.txt" else None)

    before = run([denied, write], ["unrelated.txt"])
    attempt = before["attempts"][0]
    assert attempt["checks"]["status"] == "pass" and attempt["worker"]["accepted_report"]
    assert attempt["outcome"] == "failed"
    report_check, tool_check = attempt["runtime_checks"]
    assert "缺少引用：result.txt" in report_check["stderr"] and "多余引用：unrelated.txt" in report_check["stderr"]
    assert tool_check == {"name": "tool_calls.write_file", "limit": 1, "observed": 2, "status": "fail"}
    assert not (Path(attempt["workspace"]) / "other.txt").exists()
    after = run([write], ["result.txt"], baseline=before)
    assert after["passed"] == 1
    assert after["comparison"]["attempts"][0]["improved"] == ["report.artifacts", "tool_calls.write_file"]


@pytest.mark.parametrize(("field", "value"), [
    ("report_artifacts", ["../../file"]), ("report_artifacts", ["ok", "ok"]),
    ("tool_call_limits", ["bash"]), ("tool_call_limits", {"bash": True}),
])
def test_invalid_delivery_requirements_are_rejected(tmp_path, field, value):
    case = _case(tmp_path)
    raw = json.loads(case.read_text(encoding="utf-8"))
    raw["expected"][field] = value
    case.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match=field):
        load_case(case)


def test_grade_requires_the_actual_worker_artifact(tmp_path):
    case = tmp_path / "case"
    (case / "seed").mkdir(parents=True)
    (case / "seed" / "input.txt").write_text("frozen", encoding="utf-8")
    (case / "grade.py").write_text(
        "from pathlib import Path\nimport json, sys\n"
        "assert json.loads(Path(sys.argv[-1]).read_text(encoding='utf-8')) == {'status': 'unverified'}\n"
        "assert Path('input.txt').read_text() == 'frozen'\n",
        encoding="utf-8",
    )
    (case / "fixture.json").write_text(json.dumps({
        "id": "artifact-only", "input": {"task": "produce an artifact", "seed": "seed"},
        "expected": {"checks": [{"name": "independent review", "script": "grade.py", "artifact": "visual.json"}]},
    }), encoding="utf-8")
    report = ("report", {"verdict": "PASS", "summary": "artifact delivered",
                         "artifacts": ["artifacts/n001-leaf-visual.json"]})

    def run(calls):
        value = evaluate_worker(
            "leaf", [case], provider=FakeProvider([tool_chunks([*calls, report])]), model="fake",
            output_dir=tmp_path / "eval", catalog=_catalog(tools=["write_artifact", "report"]),
            external_tools={}, skill_loader=lambda _: None,
        )
        return value["attempts"][0]

    assert run([])["outcome"] == "failed"
    assert run([("write_artifact", {"name": "visual.json", "content": '{"status":"pass"}'})])["outcome"] == "failed"
    attempt = run([("write_artifact", {"name": "visual.json", "content": '{"status":"unverified"}'})])
    assert attempt["outcome"] == "passed"
    events = EventLog(attempt["run_dir"])
    try:
        receipt, = (event["result"] for event in events.iter_events("tools")
                    if event["type"] == "tool_result" and event["tool"] == "write_artifact")
    finally:
        events.close()
    assert "运行目录" in receipt and "report.artifacts" in receipt


def test_artifact_check_rejects_older_delivery_or_modified_content(tmp_path):
    from forchat.checks import run_python_checks

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    run = tmp_path / "run"
    artifact = run / "artifacts" / "n001-leaf-review.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"verified")
    script = tmp_path / "verify.py"
    script.write_text(
        "from pathlib import Path\nimport sys\nassert Path(sys.argv[-1]).is_file()\n",
        encoding="utf-8",
    )
    events = [{"type": "worker_artifact_written", "worker_id": "n001-leaf", "delivery": 1,
               "name": "review.json", "path": "artifacts/n001-leaf-review.json",
               "sha256": sha256(b"verified").hexdigest()}]
    checks = [{"name": "report exists", "script": str(script), "artifact": "review.json", "args": []}]

    def grade(delivery):
        return run_case_checks(checks, workspace, 10, tmp_path, run_python_checks,
                               run_dir=run, events=events, worker_id="n001-leaf", delivery=delivery)

    assert grade(1)["status"] == "pass"
    assert grade(2)["status"] == "fail"
    accepted = verified_artifacts(run, events, worker_id="n001-leaf", delivery=1, names={"review.json"})
    assert accepted["review.json"].read_bytes() == b"verified"
    artifact.write_bytes(b"modified after write_artifact")
    with pytest.raises(ValueError, match="artifact changed"):
        accepted["review.json"].read_bytes()
    assert grade(1)["status"] == "fail"


def test_same_named_artifact_keeps_prior_bytes_and_reuses_identical_content(tmp_path):
    definition = WorkflowDef.from_dict({
        "name": "artifact-revisions", "entry": "root", "workers": {
            "root": {"role": "Deliver a verified artifact.", "tools": ["write_artifact", "report"]},
        },
    }, tmp_path)
    first = ("write_artifact", {"name": "review.txt", "content": "First version\n"})
    second = ("write_artifact", {"name": "review.txt", "content": "Updated version\n"})
    def respond(messages):
        replies = [message["content"] for message in messages if message["role"] == "tool"]
        if not replies:
            return tool_chunks([first, second, second])
        revision = replies[-1].splitlines()[0].removeprefix("附件已写入 ")
        return tool_chunks([("report", {"verdict": "PASS", "summary": "Delivered",
                                       "artifacts": [revision.replace("/", "\\")]})])

    runtime = Runtime(definition, FakeProvider(respond), tmp_path / "run")
    worker = runtime.start("Publish the updated revision.")
    versions = runtime.log.query(type="worker_artifact_written")
    assert len(versions) == 3
    initial, changed, repeated = [event["path"] for event in versions]
    assert initial != changed == repeated
    for event, expected in zip(versions, (b"First version\n", b"Updated version\n", b"Updated version\n"), strict=True):
        data = (runtime.dir / event["path"]).read_bytes()
        assert data == expected and sha256(data).hexdigest() == event["sha256"]
    assert worker.report.artifacts == [changed]
    assert Path(changed).name == Path(initial).name


def test_frontend_reader_keeps_the_independently_accepted_delivery(tmp_path):
    script = Path(__file__).resolve().parents[1] / "examples/frontend-handoff/run_case.py"
    load_design = runpy.run_path(str(script))["design_input"]
    run = tmp_path / "run"
    log = EventLog(run)
    try:
        for delivery, content in enumerate(("accepted", "unverified"), 1):
            path = log.artifact("designer-design-handoff.json", content, preserve_versions=True)
            log.append("worker_artifact_written", name="design-handoff.json", worker_id="designer",
                       delivery=delivery, path=path, sha256=sha256(content.encode("utf-8")).hexdigest())
            log.append("worker_done", worker_id="designer", delivery=delivery)
    finally:
        log.close()
    report = tmp_path / "evaluation.json"
    report.write_text(json.dumps({"attempts": [{
        "outcome": "passed", "checks": {"status": "pass"}, "run_dir": str(run),
        "worker": {"id": "designer", "delivery": 1},
    }]}), encoding="utf-8")
    assert load_design(report) == b"accepted"
    legacy = json.loads(report.read_text(encoding="utf-8"))
    del legacy["attempts"][0]["worker"]["delivery"]
    report.write_text(json.dumps(legacy), encoding="utf-8")
    with pytest.raises(ValueError, match="ambiguous"):
        load_design(report)
