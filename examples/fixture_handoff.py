"""Share the deterministic coordinator and report reader used by follow-up fixtures."""
import json
from pathlib import Path

from forchat.evaluation_artifacts import verified_artifacts
from forchat.evaluation_cases import load_case
from forchat.primitives import EventLog


def approved_json_artifact(evaluation, fixture_id, name):
    """Read the exact JSON artifact of an accepted, independently graded attempt."""
    evaluation = Path(evaluation).resolve()
    summary = json.loads(evaluation.read_text(encoding="utf-8"))
    attempt = next(row for row in summary["attempts"]
                   if row["fixture_id"] == fixture_id and row["outcome"] == "passed")
    cases = summary["fingerprints"]["cases"]
    index = next(i for i, row in enumerate(cases, 1) if row["id"] == fixture_id)
    case = load_case(evaluation.parent / f"inputs/case-{index:03d}/case")
    assert case.fingerprint["seed"] == cases[index - 1]["seed"], "frozen inputs changed"
    run_dir = Path(attempt["run_dir"]).resolve()
    log = EventLog(run_dir)
    try:
        artifacts = verified_artifacts(run_dir, log.read(), worker_id=attempt["worker"]["id"],
                                       delivery=attempt["worker"]["delivery"], names={name})
    finally:
        log.close()
    artifact = artifacts[name]
    relative = artifact.path.relative_to(run_dir).as_posix()
    assert relative in attempt["worker"]["report"]["artifacts"], "accepted report omitted the artifact"
    return case, json.loads(artifact.read_bytes())


class FixtureCoordinatorProvider:
    name = "fixture_coordinator_real_workers"

    def __init__(self, coordinator, worker, template="repair_driver"):
        self.coordinator = coordinator
        self.worker = worker
        self.marker = f"模板 {template}，"

    def stream(self, model, messages, tools=None):
        provider = self.coordinator if self.marker in messages[0]["content"] else self.worker
        return provider.stream(model, messages, tools)


def report_reads(log):
    reports = []
    for event in log.iter_events("tools"):
        if event["type"] == "tool_result" and event.get("tool") == "read_worker_report":
            try:
                reports.append(json.loads(event["result"]))
            except ValueError:
                reports.append({})
    return reports
