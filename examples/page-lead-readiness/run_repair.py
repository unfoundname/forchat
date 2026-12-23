"""Give the actual component workers a scripted, versioned repair handoff."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

from run_case import CHECKER, HERE, component_request, guard

from examples.fixture_handoff import FixtureCoordinatorProvider, report_reads  # noqa: E402
from forchat.checks import run_python_checks  # noqa: E402
from forchat.evaluation_cli import make_provider  # noqa: E402
from forchat.policy import Policy  # noqa: E402
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.providers import FakeProvider, tool_chunks  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402

HEADING, NOTICE = "n002-ui_component", "n003-ui_component"


def parent_script(updated_card, requests):
    reads = [("read_worker_report", {"worker_id": wid}) for wid in (HEADING, NOTICE)]
    return [
        tool_chunks([("spawn_batch", {"children": requests, "wait": True})]),
        tool_chunks(reads),
        tool_chunks([("write_file", {"path": "cards/heading.json", "content": updated_card}), *reads]),
        tool_chunks([("send_worker", {"worker_id": HEADING,
                                     "message": "heading 卡已升级到版本 2。读取 cards/heading.json，"
                                                "只更新自己的 HTML 文案，保留 CSS，按同一个 check_scope 复验。"
                                                "报告当前版本和通过的检查。"}),
                     ("wait_workers", {"worker_ids": [HEADING]})]),
        tool_chunks([*reads, ("report", {"verdict": "PASS", "summary": "Versioned repair fixture complete"})]),
    ]


def assessed(runtime, workspace):
    views = report_reads(runtime.log)
    receipts = [item.get("check_receipt") for item in views]
    workers = [w for w in runtime.workers.values() if w.template == "ui_component"]
    statuses = {w.id: {"delivery": w.delivery, "status": w.status} for w in workers}
    checks = run_python_checks(
        [{"script": CHECKER, "args": [name]} for name in ("heading", "notice")], workspace.root, 15,
    )
    assert len(receipts) == 6, views
    a1, b1, stale_a, b_after_edit, a2, b_after_repair = receipts
    verified = (
        a1 is not None and a2 is not None and b1 is not None and stale_a is None
        and b1 == b_after_edit == b_after_repair
        and a1["delivery"] == 1 and a2["delivery"] == 2
        and a1["candidate_files"]["components/heading.html"] != a2["candidate_files"]["components/heading.html"]
        and statuses == {HEADING: {"delivery": 2, "status": "done"}, NOTICE: {"delivery": 1, "status": "done"}}
        and checks["status"] == "pass"
    )
    return {"verified": verified, "component_statuses": statuses, "receipts": receipts,
            "checks": checks, "coordinator": "deterministic fixture", "worker_model": runtime.model}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    shutil.copytree(HERE / "case/seed", args.output / "workspace", ignore=shutil.ignore_patterns("__pycache__"))
    workspace = RunWorkspace.at(args.output / "workspace")
    card = json.loads((workspace.root / "cards/heading.json").read_text(encoding="utf-8"))
    revised = json.dumps({**card, "revision": 2, "label": "当前队列概览"}, ensure_ascii=False)
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "component-repair", "entry": "repair_driver",
        "limits": {"shared_workspace": True, "max_concurrent": 2, "max_wall_seconds": 120},
        "workers": {
            "repair_driver": {"role": "Coordinate this controlled specification revision.",
                              "can_spawn": ["ui_component"],
                              "tools": ["spawn_batch", "read_worker_report", "write_file", "send_worker",
                                        "wait_workers", "report"]},
            "ui_component": {"use": "ui_component", "max_rounds": 14},
        },
    }, HERE, known_tools=set(tools), worker_catalog=load_worker_catalog())
    child_provider, default_model = make_provider()
    manifest = json.loads((workspace.root / "page.json").read_text(encoding="utf-8"))
    requests = [component_request(component) for component in manifest["components"]
                if component["id"] in ("heading", "notice")]
    root_provider = FakeProvider(parent_script(revised, requests))

    policy = Policy(workspace.root)

    def protect(name, raw, scope):
        if problem := policy.check(name, raw, scope):
            return problem
        if name == "write_file" and not scope and json.loads(raw).get("path") == "cards/heading.json":
            return None
        return guard(name, raw, scope)

    runtime = Runtime(definition, FixtureCoordinatorProvider(root_provider, child_provider),
                      args.output / "run", workspace=workspace,
                      model=os.environ.get("FORCHAT_MODEL") or default_model, external_tools=tools, guard=protect)
    runtime.start("Verify both components and reassign the changed heading to its existing worker.")
    summary = assessed(runtime, workspace)
    (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return int(not summary["verified"])


if __name__ == "__main__":
    raise SystemExit(main())
