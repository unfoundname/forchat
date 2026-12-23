"""Follow a frozen design revision through the same real frontend instance."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from collections import Counter
from hashlib import sha256
from pathlib import Path

from run_case import (
    CANDIDATE,
    CHECK_SCOPE,
    DESIGN,
    HERE,
    WORKBENCH,
    candidate_check_times,
    design_input,
    guard,
    prepare,
)

from examples.fixture_handoff import FixtureCoordinatorProvider, report_reads  # noqa: E402
from forchat.check_evidence import file_fingerprints  # noqa: E402
from forchat.checks import run_python_checks  # noqa: E402
from forchat.evaluation_cases import write_json  # noqa: E402
from forchat.evaluation_cli import make_provider  # noqa: E402
from forchat.policy import Policy  # noqa: E402
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef  # noqa: E402
from forchat.primitives.store import EventLog  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.providers import FakeProvider, tool_chunks  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402

WORKER = "n002-frontend"


def first_text_only_reply(run):
    if not (run / "events.jsonl").is_file():
        raise ValueError("replay source must be a saved frontend revision run")
    log = EventLog(run)
    try:
        events = [event for event in log.iter_events() if event.get("worker_id") == WORKER]
    finally:
        log.close()
    resumed = next((index for index, event in enumerate(events)
                    if event["type"] == "worker_started" and event.get("delivery") == 2), None)
    if resumed is None:
        raise ValueError("replay source has no second delivery")
    first = events[resumed:]
    retry = next((index for index, event in enumerate(first) if event["type"] == "report_retry" and event["round"] == 1), None)
    if retry is None:
        raise ValueError("replay source did not retry a text-only first reply")
    text = next((event["text"] for event in first[:retry]
                 if event["type"] == "assistant_message" and event["round"] == 1), None)
    if not text:
        raise ValueError("replay source has no text for the first reply")
    return text


class FirstReplyReplay:
    def __init__(self, provider, text, current_worker):
        self.provider = provider
        self.text = text
        self.current_worker = current_worker
        self.used = False

    def stream(self, model, messages, tools=None):
        worker = self.current_worker()
        if not self.used and worker is not None and worker.delivery == 2:
            self.used = True
            yield {"choices": [{"delta": {"content": self.text}, "finish_reason": "stop"}]}
        else:
            yield from self.provider.stream(model, messages, tools)


def revise_spec(original, cross_file=False):
    design = json.loads(original)
    design["tokens"]["accent"] = "#315B9A"
    design["layout"]["desktop_min_width_px"] = 816
    if cross_file:
        design["components"]["results"]["status_badge"] = {
            "id": "queue-status", "radius_px": 8,
            "background_by_state": {"loading": "#EEF3FF", "error": "#FFF1E8", "empty": "#F2F1F6", "ready": "#E5F5EF"},
        }
    return json.dumps(design, ensure_ascii=False, separators=(",", ":"))


def coordinator_steps(runtime, workspace, snapshot, original_hash, revised, handoff, template_scope=False, cross_file=False):
    check = CHECK_SCOPE["checks"][0]["script"]
    read = ("read_worker_report", {"worker_id": WORKER})
    child = {
        "template": "frontend", "paths": [*sorted(CANDIDATE), check],
        "required_inputs": sorted(CANDIDATE), "required_outputs": sorted(CANDIDATE),
        "task": "本版本的实现已在工作区。读冻结设计并用本实例的检查验证现有候选。"
                "如果通过，保留两个文件并 report。此交付只验收已经提供的候选。",
    }
    if template_scope:
        denied = {**child, "task": "This child has no checker grant.", "paths": sorted(CANDIDATE)}
        spawn = ("spawn_batch", {"children": [denied, child], "wait": True})
    else:
        spawn = ("spawn", {**child, "check_scope": CHECK_SCOPE, "wait": True})
    yield tool_chunks([spawn, read])
    shutil.copytree(workspace.root, snapshot, ignore=shutil.ignore_patterns(".forchat-backups"))
    first = report_reads(runtime.log)
    if len(first) != 1 or not first[0].get("check_receipt"):
        yield tool_chunks([("report", {"verdict": "FAIL", "summary": "First candidate has no receipt."})])
        return
    yield tool_chunks([
        ("write_file", {"path": DESIGN, "content": revised, "expected_sha256": original_hash}),
        read,
    ])
    message = "冻结设计已换版。读取当前 design-handoff.json。"
    if cross_file:
        message += ("更新 App.jsx 与 styles.css。将结果区已有状态文案放在 status_badge.id 指定的元素，"
                    "data-state 使用当前 loading、error、empty 或 ready，CSS 用状态对应的背景和圆角。"
                    "保留原有请求、重试和应用筛选行为，样式放在样式表。")
    else:
        message += "只调整 styles.css，保留 App.jsx 和全部接口行为。"
    message += "用本实例的同一组检查复验当前两个候选文件及新版基准，再 report。"
    if handoff == "delta":
        message += f"\n当前设计 SHA-256 为 {sha256(revised.encode('utf-8')).hexdigest()}。"
        if cross_file:
            badge = json.loads(revised)["components"]["results"]["status_badge"]
            message += ("变动包括 accent #0D625D → #315B9A，桌面断点 768px → 816px。"
                        f"状态标记规格为 {json.dumps(badge, ensure_ascii=False)}。")
        else:
            message += ("两项变动是 accent #0D625D → #315B9A，桌面断点 768px → 816px。"
                        "核对设计和 styles.css 后直接修正这两项。")
        message += f"复验参数为 {json.dumps(CHECK_SCOPE, ensure_ascii=False)}。"
    yield tool_chunks([
        ("send_worker", {"worker_id": WORKER, "message": message}),
        ("wait_workers", {"worker_ids": [WORKER], "timeout_seconds": 150}),
        read,
        ("report", {"verdict": "PASS", "summary": "The coordinator collected both deliveries."}),
    ])


def assess(runtime, case, revised_case, snapshot, workspace, template_scope=False, cross_file=False):
    reports = report_reads(runtime.log)
    receipts = [row.get("check_receipt") for row in reports]
    events = [e for e in runtime.log.read() if e.get("worker_id") == WORKER]
    candidate = file_fingerprints(workspace.root, sorted(CANDIDATE))
    old = file_fingerprints(snapshot, sorted(CANDIDATE)) if snapshot.is_dir() else None
    case_checks = {}
    for name, folder, target in (("v1", case, snapshot), ("v2", revised_case, workspace.root)):
        if target.is_dir() and (name == "v1" or len(reports) == 3):
            case_checks[name] = run_python_checks([{"script": str((folder / "grade.py").resolve())}],
                                                   target, 45, trusted_root=folder)["checks"][0]
    start = next((e["ts"] for e in events if e["type"] == "worker_started" and e["delivery"] == 2), None)
    target = runtime.workers.get(WORKER)
    tools = [e for e in runtime.log.iter_events("tools") if e.get("worker_id") == WORKER
             and start is not None and e["ts"] >= start]
    verified_at = candidate_check_times(tools, workspace.root)
    changed = sorted(name for name in CANDIDATE if old and candidate and old[name] != candidate[name])
    denied = [{"reason": e["reason"], "path": e.get("path")} for e in runtime.log.query(type="spawn_rejected")]
    expected_denials = [{"reason": "check_unavailable", "path": CHECK_SCOPE["checks"][0]["script"]}] if template_scope else []
    accepted = (
        len(receipts) == 3 and receipts[0] and receipts[1] is None and receipts[2]
        and receipts[0]["delivery"] == 1 and receipts[2]["delivery"] == 2
        and receipts[0]["candidate_files"] == old and receipts[2]["candidate_files"] == candidate
        and receipts[0]["baseline"] != receipts[2]["baseline"]
        and len(runtime.workers) == 2 and target and target.delivery == 2 and target.status == "done"
        and changed == (sorted(CANDIDATE) if cross_file else ["styles.css"]) and verified_at
        and denied == expected_denials
        and all(case_checks.get(name, {}).get("status") == "pass" for name in ("v1", "v2"))
    )
    return {
        "verified": bool(accepted), "worker": WORKER if target else None, "receipts": receipts,
        "spawn_rejections": denied,
        "changed_candidate_files": changed, "independent_checks": case_checks,
        "first_checked_revision_seconds": round(min(verified_at) - start, 3) if verified_at else None,
        "revision_rounds": sum(e["type"] == "round_start" and e["ts"] >= start for e in events)
        if start is not None else None,
        "revision_tool_calls": dict(Counter(e["tool"] for e in tools if e["type"] == "tool_call")),
        "continue_delivery_retries": sum(e["type"] == "report_retry" and e.get("continue_delivery") is True
                                         for e in events if start is not None and e["ts"] >= start),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--renderer", type=Path, default=WORKBENCH)
    parser.add_argument("--handoff", choices=("paths", "delta"), default="paths")
    parser.add_argument("--cross-file", action="store_true", help="revise both the status markup and its stylesheet")
    parser.add_argument("--replay-first-text", type=Path, help="replay a saved text-only first reply to the second delivery")
    parser.add_argument("--template-check-scope", action="store_true",
                        help="declare the check on the template and dispatch a batch with one denied item")
    args = parser.parse_args()
    replay_text = first_text_only_reply(args.replay_first_text) if args.replay_first_text else None
    output = args.output.resolve()
    original = design_input(None)
    case = prepare(output, args.renderer, original)
    revised = revise_spec(original, args.cross_file)
    revised_case = output / "case-v2"
    shutil.copytree(case, revised_case)
    (revised_case / "seed" / DESIGN).write_bytes(revised.encode("utf-8"))
    shutil.copytree(case / "seed", output / "workspace")
    workspace = RunWorkspace.at(output / "workspace")
    for file in sorted(CANDIDATE):
        shutil.copyfile(HERE / "reference" / file, workspace.root / file)
    tools = build()
    root_tools = ["spawn_batch" if args.template_check_scope else "spawn",
                  "read_worker_report", "write_file", "send_worker", "wait_workers", "report"]
    child = {"use": "frontend", "require_checks": True, "max_rounds": 18}
    if args.template_check_scope:
        child["check_scope"] = CHECK_SCOPE
    definition = WorkflowDef.from_dict({
        "name": "frontend-revision", "entry": "repair_driver",
        "limits": {"shared_workspace": True, "max_concurrent": 1, "max_wall_seconds": 240},
        "workers": {
            "repair_driver": {"role": "Coordinate the fixed design revision.", "can_spawn": ["frontend"],
                              "tools": root_tools},
            "frontend": child,
        },
    }, HERE, known_tools=set(tools), worker_catalog=load_worker_catalog())
    policy = Policy(workspace.root)
    original_hash = sha256(original).hexdigest()

    def protect(name, raw, scope):
        if problem := policy.check(name, raw, scope):
            return problem
        payload = json.loads(raw)
        if not scope and name == "write_file" and payload.get("path") == DESIGN:
            if payload.get("content") == revised and payload.get("expected_sha256") == original_hash:
                return None
            return "只允许替换为已冻结的新版设计。"
        return guard(name, raw, scope)

    provider, default_model = make_provider()
    model = os.environ.get("FORCHAT_MODEL") or default_model
    parent = FakeProvider(lambda _: next(steps))
    replay = None
    if replay_text is not None:
        replay = FirstReplyReplay(provider, replay_text, lambda: runtime.workers.get(WORKER))
        provider = replay
    runtime = Runtime(definition, FixtureCoordinatorProvider(parent, provider), output / "run",
                      model=model, workspace=workspace, external_tools=tools, guard=protect)
    snapshot = output / "v1-delivery"
    steps = coordinator_steps(runtime, workspace, snapshot, original_hash, revised, args.handoff,
                              template_scope=args.template_check_scope, cross_file=args.cross_file)
    runtime.start("Check the current frontend and then apply the next design in the same worker.")
    result = assess(runtime, case, revised_case, snapshot, workspace, template_scope=args.template_check_scope,
                    cross_file=args.cross_file)
    result["check_scope_source"] = "template" if args.template_check_scope else "instance"
    result.update(model=model, handoff=args.handoff, cross_file=args.cross_file,
                  design_sha256=[original_hash, sha256(revised.encode("utf-8")).hexdigest()])
    if replay is not None:
        result["replayed_first_reply_from"] = str(args.replay_first_text.resolve())
        result["verified"] = result["verified"] and replay.used and result["continue_delivery_retries"] == 1
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return int(not result["verified"])


if __name__ == "__main__":
    raise SystemExit(main())
