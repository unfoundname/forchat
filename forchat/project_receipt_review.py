"""Continue the original review team on evidence already owned by the project."""
import argparse
import json
from pathlib import Path

from .frontend_candidate import read_saved_receipt
from .heavy_check_scope import query
from .primitives import EventLog
from .workflows import WorkflowDef


def original_reviewer(events, receipt):
    creators = {}
    issued = set()
    for event in events:
        worker = event.get("worker_id")
        if event["type"] == "worker_created":
            creators[worker] = event
        if event.get("tool") != "verify_frontend_candidate":
            continue
        key = (worker, event.get("tool_call_id"))
        if event["type"] == "tool_call" and "receipt" not in str(event.get("arguments", "")):
            issued.add(key)
        if event["type"] == "tool_result" and key in issued and json.dumps(receipt) in str(event.get("result","")):
            owner = creators[worker]
            return owner, creators[owner["parent"]]
    raise ValueError("运行日志中找不到签发该回执的负责人及统筹")


def main(argv, assemble):
    parser = argparse.ArgumentParser(prog="forchat --review-receipt")
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--question", default="逐项说明本次回执的实际观测、结论以及证据边界。")
    args = parser.parse_args(argv)
    file = args.receipt.absolute()
    run = file.parent.parent.parent
    name = file.relative_to(run).as_posix()
    evidence = read_saved_receipt(run, name)
    owner, parent = original_reviewer(EventLog.iter_existing(run), name)
    owner_id, lead_id = owner["worker_id"], parent["worker_id"]
    workspace = (owner.get("dispatch_preflight") or {}).get("workspace")
    if not workspace or Path(workspace).resolve() != Path.cwd().resolve():
        raise ValueError("请从回执签发时的项目目录发起复核")
    sha = evidence["commit"]
    if query(Path.cwd(), "rev-parse", "--verify", f"{sha}^{{commit}}").strip() != sha:
        raise ValueError("当前项目缺少回执对应的提交")
    goal = (f"只读复核提交 {sha} 的既有回执 {name}。由原独验 {owner_id} 补读这份回执，"
            f"{args.question} 收齐本轮报告后再交回。")
    roles = {parent["template"]: {"role": "你是本次只读复核的统筹。使用 send_worker 续派原负责人并等待其本轮报告。",
                                 "tools": ["wait_workers","read_worker_report","report"], "can_spawn":[owner["template"]]},
             owner["template"]: {"role": "按统筹要求补读指定的既有回执，依据本次读到的观测 report。",
                                 "tools":["verify_frontend_candidate","report"]}}
    wf = WorkflowDef.from_dict({"name":"heavy","entry":parent["template"],"workers":roles,
                                "limits":{"max_workers":2,"shared_workspace":True}},run,
                               known_tools={"verify_frontend_candidate"})
    rt = assemble(wf, run, receipt_only=name)
    previous_guard = rt.guard
    def guard(op, raw, scope):
        if op == "send_worker" and json.loads(raw).get("worker_id") != owner_id:
            return "本次只读复核只允许续派原签发人"
        return previous_guard(op,raw,scope)
    rt.guard = guard
    try:
        reviewer = rt.workers[owner_id]
        before = reviewer.delivery
        goal += (f" 宿主记录该负责人已交付第 {before} 轮。send_worker 的 after_delivery 使用 {before}，"
                 f"等待第 {before+1} 轮交付后再读取该轮报告。只需 report，无需另外写文件。")
        lead = rt.resume_worker(lead_id, task=goal)
        reviewer = rt.workers[owner_id]
        for w in (reviewer, lead):
            if w.report:
                print(f"{w.id} #{w.delivery} {w.report.verdict} {w.report.summary}")
        read_back = any(e["type"] == "tool_result" and e.get("worker_id") == owner_id
                        and e.get("delivery") == reviewer.delivery and e.get("tool") == "verify_frontend_candidate"
                        and json.dumps(name) in str(e.get("result","")) for e in EventLog.iter_existing(run))
        return 0 if read_back and reviewer.delivery > before and all(
            w.status=="done" and w.report and w.report.verdict=="PASS" for w in (reviewer,lead)) else 1
    finally:
        rt.log.close()
