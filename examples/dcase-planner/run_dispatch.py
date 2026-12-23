"""Dispatch approved fixture trials through ForChat and reject outdated inputs."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from run_case import ARTIFACT, HERE, ROOT, read

from examples.fixture_handoff import approved_json_artifact
from forchat.evaluation_cases import write_json
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def recorded_plan(evaluation, scenario):
    case, plan = approved_json_artifact(evaluation, f"dcase-planner-{scenario}", ARTIFACT)
    for path, original in (("trial.py", HERE / "trial.py"), ("baseline.py", ROOT / "examples/baseline-runner/baseline.py")):
        assert (case.seed / path).read_bytes() == original.read_bytes(), f"unexpected fixture program: {path}"
    assert plan["baseline"] == read(case.seed / "baseline-release.json")
    brief = read(case.seed / "planning-brief.json")
    assert plan["stop"] == brief["stop"] and plan["stop"]["timeout_seconds"] == 10
    if scenario == "current":
        assert plan["verdict"] == "PASS" and plan["trials"] == brief["available_trials"]
        assert [trial["id"] for trial in plan["trials"]] == ["control", "margin-10"]
    else:
        assert plan["verdict"] == "FAIL" and not plan["trials"]
    return case, plan


def bounded_trial_tools(plan):
    tools = build()
    schema, execute = tools["bash"]

    def limited(raw):
        return execute(json.dumps({**json.loads(raw), "timeout_seconds": plan["stop"]["timeout_seconds"]}))

    tools["bash"] = schema, limited
    return tools


def replay(folder, case, plan, *, changed=False):
    root = folder / "workspace"
    shutil.copytree(case.seed, root)
    if changed:
        model = root / "out/model.json"
        model.write_bytes(model.read_bytes() + b"\n")
    entries = {f"trial_{i}": trial for i, trial in enumerate(plan["trials"])}
    tools = bounded_trial_tools(plan)
    workers = {"root": {"role": "Dispatch the accepted fixed plan.", "can_spawn": list(entries),
                        "tools": ["spawn", "report"]}}
    for template, trial in entries.items():
        assert trial["argv"] == ["python", "trial.py", trial["id"]] and trial["output"] == f"trial-{trial['id']}.json"
        workers[template] = {"role": "Run the approved sensitivity comparison.", "tools": ["bash", "report"],
                             "command_scope": [{"command": trial["argv"], "outputs": [trial["output"]]}]}
    workflow = WorkflowDef.from_dict({
        "name": "dcase-plan-replay", "entry": "root", "workers": workers,
        "limits": {"shared_workspace": True, "max_concurrent": 1, "max_wall_seconds": 25},
    }, folder, known_tools=set(tools))

    def report(verdict, message):
        return tool_chunks([("report", {"verdict": verdict, "summary": message})])

    def respond(messages):
        system = messages[0]["content"]
        replies = [row["content"] for row in messages if row["role"] == "tool"]
        for name, recipe in entries.items():
            if f"模板 {name}，" in system:
                if not replies:
                    return tool_chunks([("bash", {"command": recipe["argv"]})])
                return report("PASS" if "\nexit=0" in replies[-1] else "FAIL", "试验命令已返回")
        if not entries or replies and "status=done" not in replies[-1]:
            return report("FAIL", "计划阻塞或前序试验失败")
        if len(replies) == len(entries):
            return report("PASS", "已顺序执行计划中的两项")
        template, recipe = list(entries.items())[len(replies)]
        hashes = {**plan["baseline"]["artifact_sha256"], **plan["baseline"]["input_sha256"]}
        pins = [{"path": path, "sha256": digest} for path, digest in hashes.items()]
        return tool_chunks([("spawn", {"template": template, "task": recipe["id"], "wait": True,
                                       "paths": [recipe["output"]], "required_outputs": [recipe["output"]],
                                       "required_inputs": pins})])

    runtime = Runtime(workflow, FakeProvider(respond), folder / "run", workspace=RunWorkspace.at(root),
                      external_tools=tools, guard=Policy(root).check)
    try:
        worker = runtime.start("Replay the verified plan in the local runtime.")
        started = [row["template"] for row in runtime.log.query(type="worker_started") if row["template"] != "root"]
        commands = [row["arguments"].get("command") for row in runtime.log.iter_events("tools")
                    if row["type"] == "tool_call" and row["tool"] == "bash"]
        blocked = runtime.log.query(type="spawn_rejected")
        executable = bool(plan["trials"]) and not changed
        rejections = [row["reason"] for row in blocked]
        verified = (started == (list(entries) if executable else [])
                    and rejections == (["input_unavailable"] if changed else [])
                    and commands == ([trial["argv"] for trial in entries.values()] if executable else []))
        changes = None
        if executable:
            left, right = [read(root / trial["output"])["rows"] for trial in plan["trials"]]
            assert [row["id"] for row in left] == [row["id"] for row in right]
            changes = sum(a["decision"] != b["decision"] for a, b in zip(left, right, strict=True))
            verified = verified and worker.status == "done" and changes == 2
        else:
            verified = verified and worker.report.verdict == "FAIL"
        return {"verified": verified, "started_trials": started, "commands": commands, "decision_changes": changes,
                "retain": "control" if changes is not None and changes > plan["stop"]["max_decision_changes"] else None,
                "rejection": rejections, "run": str(runtime.dir)}
    finally:
        runtime.log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    current, plan = recorded_plan(args.evaluation, "current")
    stale, blocked = recorded_plan(args.evaluation, "stale")
    results = {"current": replay(output / "current", current, plan),
               "published_blocker": replay(output / "published-blocker", stale, blocked),
               "changed_after_plan": replay(output / "changed-after-plan", current, plan, changed=True)}
    write_json(output / "summary.json", results)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
