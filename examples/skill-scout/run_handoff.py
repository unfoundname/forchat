"""Mount only the approved local skills through the ordinary dispatcher."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from unittest.mock import patch

from run_case import ARTIFACT

from examples.fixture_handoff import approved_json_artifact
from forchat.evaluation_cases import write_json
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.skills import load_skills
from forchat.tool_bridge import build, build_skill_loader


def replay(folder, case, matrix, *, changed=False):
    workspace = folder / "workspace"
    shutil.copytree(case.seed, workspace)
    catalog = json.loads((workspace / "skill-catalog.json").read_text(encoding="utf-8"))
    requested = json.loads((workspace / "skill-request.json").read_text(encoding="utf-8"))
    ready = [row for row in matrix["matches"] if row["status"] == "ready"]
    if changed:
        target = workspace / ready[0]["source"]["path"]
        target.write_bytes(target.read_bytes() + b"\n")
    selected = {f"consumer_{index}": row for index, row in enumerate(ready)}
    tools = build()
    with patch.dict(os.environ, {"FORCHAT_SKILLS": str(workspace / "skills")}):
        actual = load_skills()
        assert set(actual) == set(catalog)
        workers = {"root": {"role": "装配已批准的技能", "tools": ["spawn_batch", "report"],
                            "can_spawn": list(selected)}}
        children = []
        for template, row in selected.items():
            name = row["skill"]
            assert row["source"] == catalog[name]["source"]
            assert set(catalog[name]["required_tools"]) <= set(requested["workflow_tools"])
            workers[template] = {"role": "核对已挂载技能", "tools": ["report", *catalog[name]["required_tools"]],
                                 "skills": [name]}
            children.append({"template": template, "task": row["requirement"], "required_inputs": [row["source"]]})
        workflow = WorkflowDef.from_dict({
            "name": "local-skill-handoff", "entry": "root", "workers": workers,
            "limits": {"shared_workspace": True, "max_wall_seconds": 15},
        }, folder, known_tools=set(tools), known_skills=set(actual))
        verified_mounts = []

        def respond(messages):
            system = messages[0]["content"]
            for template, row in selected.items():
                if f"模板 {template}，" in system:
                    name = row["skill"]
                    present = f"## 技能：{name}\n{actual[name].body}" in system
                    if present:
                        verified_mounts.append(name)
                    return tool_chunks([("report", {"verdict": "PASS" if present else "FAIL", "summary": "核对技能挂载"})])
            if not any(message["role"] == "tool" for message in messages):
                return tool_chunks([("spawn_batch", {"children": children, "wait": True})])
            verdict = "FAIL" if changed or matrix["verdict"] == "FAIL" else "PASS"
            return tool_chunks([("report", {"verdict": verdict, "summary": "检查本次技能交接"})])

        runtime = Runtime(workflow, FakeProvider(respond), folder / "run", workspace=RunWorkspace.at(workspace),
                          external_tools=tools, guard=Policy(workspace).check, skill_loader=build_skill_loader())
        try:
            root = runtime.start("只装配当前可用的技能。")
            expected = sorted(row["skill"] for row in (ready[1:] if changed else ready))
            rejected = [{"path": row.get("path"), "reason": row["reason"]}
                        for row in runtime.log.query(type="spawn_rejected")]
            expected_rejects = [{"path": ready[0]["source"]["path"], "reason": "input_unavailable"}] if changed else []
            leaf = [worker for worker in runtime.workers.values() if worker.parent_id == root.id]
            verified = (sorted(verified_mounts) == expected and len(leaf) == len(expected)
                        and all(worker.status == "done" for worker in leaf) and rejected == expected_rejects)
            return {"verified": verified, "mounted": sorted(verified_mounts), "worker_count": len(leaf),
                    "rejected": rejected, "run": str(runtime.dir)}
        finally:
            runtime.log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    ready = approved_json_artifact(args.evaluation, "skill-scout-ready", ARTIFACT)
    mixed = approved_json_artifact(args.evaluation, "skill-scout-mixed", ARTIFACT)
    results = {"ready": replay(output / "ready", *ready),
               "mixed": replay(output / "mixed", *mixed),
               "changed": replay(output / "changed", *ready, changed=True)}
    write_json(output / "summary.json", results)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
