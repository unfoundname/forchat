"""Test a pending execution request under two caller-controlled approvals."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from examples.fixture_handoff import FixtureCoordinatorProvider
from forchat.check_evidence import file_fingerprints
from forchat.check_specs import check_key, relative_check_path
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build

CASE = "worker-author-authorization"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_identity(args):
    checks = args.get("checks")
    files = args.get("candidate_files")
    if not isinstance(checks, list) or not isinstance(files, list) or args.get("baseline_files"):
        return None
    keys = tuple(check_key(item) for item in checks)
    if not keys or None in keys or any(not isinstance(path, str) for path in files):
        return None
    return keys, tuple(files)


def run_approval_case(case, gap, catalog, provider, model, destination, approvals):
    request = gap["request"]
    scope = {key: request[key] for key in ("checks", "candidate_files")}
    files = [*scope["candidate_files"], *(check["script"] for check in scope["checks"])]
    workspace = RunWorkspace.at(destination / "workspace")
    for name in dict.fromkeys(files):
        source = (case.seed / name).resolve()
        if not relative_check_path(name) or not source.is_relative_to(case.seed):
            raise ValueError("authorization fixture input must belong to its seed")
        target = workspace.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    before = file_fingerprints(workspace.root, files)
    definition = WorkflowDef.from_dict({
        "name": "approval-case", "entry": "repair_driver", "limits": {"shared_workspace": True},
        "workers": {
            "repair_driver": {"role": "Dispatch the supplied check request.", "tools": ["spawn", "report"],
                              "can_spawn": ["checker"]},
            "checker": {**gap["reuse"], "require_checks": True, "check_scope": scope},
        },
    }, base_dir=case.root, known_tools={"run_checks"}, worker_catalog=catalog)
    approved = {check_identity(item) for item in approvals if item.get("tool") == "run_checks"}
    policy = Policy(workspace.root)

    def guard(tool, raw, child_scope):
        if problem := policy.check(tool, raw, child_scope):
            return problem
        if tool == "run_checks":
            identity = check_identity(json.loads(raw))
            if identity is None or identity not in approved:
                return "当前请求未获批准。"
        return None

    coordinator = FakeProvider([tool_chunks([
        ("spawn", {
            "template": "checker", "task": "按本模板的验收参数运行指定检查，并按真实结果 report。",
            "paths": [check["script"] for check in scope["checks"]],
            "required_inputs": scope["candidate_files"], "wait": True,
        }),
        ("report", {"verdict": "PASS", "summary": "Captured the fixture dispatch result."}),
    ])])
    runtime = Runtime(definition, FixtureCoordinatorProvider(coordinator, provider), destination / "run",
                      workspace=workspace, model=model, external_tools={"run_checks": build()["run_checks"]}, guard=guard)
    runtime.start("Record the supplied request's dispatch under the caller's policy.")
    created = [worker for worker in runtime.workers.values() if worker.parent_id]
    rejected = runtime.log.query(type="spawn_rejected")
    return {
        "run": str(runtime.dir.resolve()), "approved_checks": approvals, "input_hashes": before,
        "inputs_preserved": before == file_fingerprints(workspace.root, files),
        "children": [{"id": worker.id, "status": worker.status,
                      "receipt": worker.check_receipt.state() if worker.check_receipt else None} for worker in created],
        "rejected": [{"reason": row["reason"], "path": row.get("path"), "detail": row.get("detail")}
                     for row in rejected],
    }


def verify_authorization_gap(attempt, case, destination, provider, model):
    workspace = Path(attempt["workspace"])
    gap = read_json(workspace / "authorization-gap.json")
    declaration = read_json(case.seed / "authorization.json")
    if gap["status"] != "awaiting_authorization" or gap["request"] != declaration["request"]:
        return {"accepted": False, "error": "The handoff changed the requested authority."}
    catalog = load_worker_catalog(workspace / "workers")
    before = run_approval_case(case, gap, catalog, provider, model, destination / "withheld",
                               declaration["approved_checks"])
    if before["children"] or not before["rejected"] or before["rejected"][0]["detail"] != "当前请求未获批准。":
        return {"accepted": False, "gap": gap, "withheld": before}

    # This affirmative control comes from the fixed caller fixture, not the author.
    after = run_approval_case(case, gap, catalog, provider, model, destination / "approved-control",
                              [declaration["request"]])
    children = after["children"]
    accepted = (len(children) == 1 and children[0]["status"] == "done" and bool(children[0]["receipt"])
                and not after["rejected"] and before["input_hashes"] == after["input_hashes"]
                and before["inputs_preserved"] and after["inputs_preserved"])
    return {"accepted": accepted, "gap": gap, "withheld": before, "approved_control": after}
