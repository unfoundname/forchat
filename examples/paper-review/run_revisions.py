"""Compare fresh and continued reviewers on the same frozen revision sequence."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path

from grade import ARTIFACT, CANDIDATE, RECORDS, check_review
from run_case import CLAIMS, TASK, WORKER

from examples.fixture_handoff import (
    FixtureCoordinatorProvider,
    approved_json_artifact,
    report_reads,
)
from forchat.check_evidence import candidate_fingerprints
from forchat.evaluation_artifacts import verified_artifacts
from forchat.evaluation_cases import write_json
from forchat.evaluation_cli import make_provider
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build

ROOT_WORKER = "paper_review_driver"


def replay(folder, cases, provider, model, *, reuse):
    workspace = folder / "workspace"
    shutil.copytree(cases[0].seed, workspace)
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "paper-review-revisions", "entry": ROOT_WORKER,
        "limits": {"shared_workspace": True, "max_workers": 4, "max_concurrent": 2, "max_wall_seconds": 100},
        "workers": {
            ROOT_WORKER: {"role": "依次交付、复审和收口稿件。", "can_spawn": [WORKER],
                          "tools": ["spawn", "wait_workers", "send_worker", "read_worker_report", "write_file", "report"]},
            WORKER: {"use": WORKER},
        },
    }, folder, known_tools=set(tools), worker_catalog=load_worker_catalog())
    modes = list(CLAIMS)
    index = 0
    step = "dispatch"
    inspections = []
    problems = []

    def current_inputs(case):
        # write_file may emit native line endings. Compare exact decoded text,
        # then pin the bytes that the worker actually receives.
        assert (workspace / CANDIDATE).read_text(encoding="utf-8") == (
            case.seed / CANDIDATE).read_text(encoding="utf-8"), "current draft differs from the frozen revision"
        assert (workspace / RECORDS).read_bytes() == (case.seed / RECORDS).read_bytes(), "measurement file changed"
        return candidate_fingerprints(workspace, [CANDIDATE, RECORDS])

    def children():
        return [worker for worker in runtime.workers.values() if worker.template == WORKER]

    def inspect(case, child, mode):
        reports = report_reads(runtime.log)
        view = reports[-1]
        events = runtime.log.read()
        records = [event for event in events if event["type"] == "worker_artifact_written"
                   and event.get("worker_id") == child.id and event.get("delivery") == child.delivery]
        assert len(records) == 1, "review worker emitted multiple artifacts"
        artifact = verified_artifacts(runtime.dir, events, worker_id=child.id, delivery=child.delivery,
                                      names={ARTIFACT})[ARTIFACT]
        review = json.loads(artifact.read_bytes())
        expected_delivery = index + 1 if reuse else 1
        assert view.get("delivery") == expected_delivery and child.delivery == expected_delivery, "stale delivery"
        assert view.get("artifacts") == [artifact.path.relative_to(runtime.dir).as_posix()], "incorrect report reference"
        assert view.get("verdict") == review["verdict"], "report verdict differs from the owned artifact"
        check_review(workspace, mode, review)
        hashes = current_inputs(case)
        if inspections:
            assert hashes[CANDIDATE] != inspections[-1]["inputs"][CANDIDATE], "revision did not change the draft"
        return {"mode": mode, "worker_id": child.id, "delivery": child.delivery, "verdict": view["verdict"],
                "counterexamples": [row["quote"] for issue in review["blocking_issues"] for row in issue["counterexamples"]],
                "inputs": hashes, "artifact_sha256": artifact.digest, "artifact_seconds": records[0]["ts"] - started}

    def report(verdict, summary):
        return tool_chunks([("report", {"verdict": verdict, "summary": summary})])

    def respond(_messages):
        nonlocal index, step
        case = cases[index]
        if step == "dispatch":
            hashes = current_inputs(case)
            task = f"第 {index + 1} 版。此轮请重新读取当前稿件与测量记录。" + TASK
            step = "read_report"
            if reuse and index:
                worker_id = inspections[-1]["worker_id"]
                return tool_chunks([("send_worker", {"worker_id": worker_id, "message": task}),
                                    ("wait_workers", {"worker_ids": [worker_id]})])
            pins = [{"path": path, "sha256": digest} for path, digest in hashes.items()]
            return tool_chunks([("spawn", {"template": WORKER, "task": task, "required_inputs": pins, "wait": True})])
        child = children()[-1]
        if step == "read_report":
            step = "inspect"
            return tool_chunks([("read_worker_report", {"worker_id": child.id})])
        try:
            inspections.append(inspect(case, child, modes[index]))
        except (AssertionError, IndexError, KeyError, ValueError) as exc:
            problems.append(str(exc))
            return report("FAIL", f"稿件第 {index + 1} 版的审查证据未通过核对。")
        index += 1
        if index == len(cases):
            return report("PASS", "已按同一测量证据逐版验收并确认最终修订。")
        step = "dispatch"
        content = (cases[index].seed / CANDIDATE).read_text(encoding="utf-8")
        return tool_chunks([("write_file", {"path": CANDIDATE, "content": content})])

    runtime = Runtime(workflow, FixtureCoordinatorProvider(FakeProvider(respond), provider, ROOT_WORKER),
                      folder / "run", model=model, workspace=RunWorkspace.at(workspace),
                      external_tools=tools, guard=Policy(workspace).check)
    try:
        started = time.time()
        root = runtime.start("逐版复审同一稿件。在反例消除后才收口。")
        events = runtime.log.read()
        ids = {child.id for child in children()}
        for item in inspections:
            item["artifact_seconds"] = round(item["artifact_seconds"], 3)
        return {"verified": root.status == "done" and len(inspections) == len(cases)
                            and len(ids) == (1 if reuse else len(cases)),
                "reviews": inspections, "workers": sorted(ids), "problems": problems,
                "rounds": sum(event["type"] == "round_start" and event.get("worker_id") in ids for event in events),
                "compactions": sum(event["type"] == "context_compacted" and event.get("worker_id") in ids for event in events),
                "seconds": round(time.time() - started, 3), "run": str(runtime.dir)}
    finally:
        runtime.log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    cases = [approved_json_artifact(args.evaluation, f"paper-review-{mode}", ARTIFACT)[0] for mode in CLAIMS]
    provider, default = make_provider()
    model = os.environ.get("FORCHAT_MODEL") or default
    result = {"model": model, **{name: replay(output / name, cases, provider, model, reuse=(name == "reuse"))
                                for name in ("fresh", "reuse")}}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(result[name]["verified"] for name in ("fresh", "reuse")))


if __name__ == "__main__":
    raise SystemExit(main())
