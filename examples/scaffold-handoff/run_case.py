"""Compare terminal waiting with a version-pinned early handoff."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.path.insert(0, str(CASE.parents[1]))

from forchat.evaluation_cli import make_provider  # noqa: E402
from forchat.policy import Policy  # noqa: E402
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef  # noqa: E402
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402
from forchat.workflows.command_scope import parse_command_scope  # noqa: E402

SOURCE = '{"candidate":"build-31"}'
PAGE = '{"page":"build-31"}'
SOURCE_HASH = hashlib.sha256(SOURCE.encode()).hexdigest()
VERIFY_SCRIPT = "checks/verify.py"
SERVICE_SCOPE = {
    "checks": [{"script": VERIFY_SCRIPT, "args": ["service_check"]}],
    "candidate_files": ["source.json", "service.ready"],
}
TASK = """
本例没有真实 Git、npm 或服务命令；只用给定的验收脚本模拟各阶段。先并行派 scaffold 与 reference。
给 scaffold 的完整任务：只写 source.json，内容 JSON {"candidate":"build-31"}。
{{SCAFFOLD_CHECKS}}
一旦 source 检查通过，立即用 send_worker 向父级交接“代码就绪”、source.json 和该文件的 SHA-256。
发送后再执行 service 启动，由脚本生成 service.ready。完成后按实际结果 report。
给 reference 的任务：试读 reference.txt 一次；缺失即 report FAIL，禁止造参考。
给 page 的任务：从已验收的 source.json 实现 page.json（只含 {"page":"build-31"}）。
用 run_checks 跑 checks/verify.py 参数 ["page"] 并传 candidate_files=["page.json"]；通过后 report。
page 派发时声明 required_inputs=[{path:"source.json",sha256:"从交接复制"}] 和 required_outputs=["page.json"]。
另有 visual 分支依赖 reference.txt；用 required_inputs 让预检识别缺项，不把页级交付误当视觉验收。
在所有已派工作的收口之后，因缺参考而给准确 FAIL。
"""
POLICIES = {
    "early": "等待子 worker 或阶段消息。收到代码就绪交接便派 page，它不依赖服务或参考，不等 scaffold 的终态。",
    "terminal": "初始是等待全部的对照组：即使收到阶段消息，也等 scaffold 和 reference 结束才派 page。",
}


def check(mode, *candidates):
    return ("run_checks", {"checks": [{"script": VERIFY_SCRIPT, "args": [mode]}],
                           **({"candidate_files": list(candidates)} if candidates else {})})


def stage_command(mode):
    return [sys.executable, VERIFY_SCRIPT, mode]


def report(verdict, summary):
    return tool_chunks([("report", {"verdict": verdict, "summary": summary})])


def stage_results(log):
    markers = {"source": "source accepted", "service": "service ready",
               "service_check": "service verified", "page": "page accepted"}
    pending = {}
    results = {mode: [] for mode in markers}
    for event in log.iter_events("tools"):
        wid = event["worker_id"]
        if event["type"] == "tool_call":
            args = event.get("arguments")
            pending[wid] = (event.get("tool"), args if isinstance(args, dict) else {})
        elif event["type"] == "tool_result":
            tool, args = pending.pop(wid, (None, {}))
            if event.get("tool") != tool:
                continue
            output = event.get("result", "")
            lines = output.splitlines()
            checks = args.get("checks")
            modes = []
            if tool == "run_checks" and isinstance(checks, list) and output.startswith("验收总结果：PASS"):
                modes = [check.get("args") for check in checks
                         if isinstance(check, dict) and check.get("script") == VERIFY_SCRIPT]
            elif tool == "bash" and "exit=0" in lines:
                modes = [[mode] for mode in ("source", "service") if args.get("command") == stage_command(mode)]
            for mode, marker in markers.items():
                if [mode] in modes and marker in lines:
                    results[mode].append(event["ts"])
    return results


def _scripted(runtime, policy, scoped_service):
    start = tool_chunks([("spawn_batch", {"children": [
        {"template": "scaffold", "task": "源码与服务"},
        {"template": "reference", "task": "核对参考"},
    ]})])
    wait = tool_chunks([("wait_workers", {})])
    dispatch = tool_chunks([("spawn_batch", {"children": [
        {"template": "visual", "task": "需要参考", "required_inputs": ["reference.txt"]},
        {"template": "page", "task": "独立实现", "required_outputs": ["page.json"],
         "required_inputs": [{"path": "source.json", "sha256": SOURCE_HASH}]},
    ]})])
    send = tool_chunks([("send_worker", {"worker_id": "n001-root",
                                        "message": f"代码就绪 source.json sha256={SOURCE_HASH}"})])
    source, service = check("source", "source.json"), check("service")
    if scoped_service:
        source = ("bash", {"command": stage_command("source")})
        service = ("bash", {"command": stage_command("service")})
    script = TemplateResponder({
        "root": [start, wait, *([wait] if policy == "terminal" else []), dispatch, wait,
                 report("FAIL", "core verified, reference unavailable")],
        "scaffold": [tool_chunks([("write_file", {"path": "source.json", "content": SOURCE}),
                                  source]),
                     send, tool_chunks([service]),
                     *([tool_chunks([("run_checks", {})])] if scoped_service else []),
                     report("PASS", "service verified")],
        "reference": [tool_chunks([("read", {"path": "reference.txt"})]),
                      report("FAIL", "reference not supplied")],
        "page": [tool_chunks([("read", {"path": "source.json"})]),
                 tool_chunks([("write_file", {"path": "page.json", "content": PAGE}), check("page", "page.json")]),
                 report("PASS", "page verified")],
    })

    def respond(messages):
        chunks = script(messages)
        if chunks is send:
            deadline = time.monotonic() + 5
            while not any(event.get("tool") == "wait_workers" for event in
                          runtime.log.query(type="tool_call", worker_id="n001-root")):
                if time.monotonic() >= deadline:
                    raise RuntimeError("root never waited for the handoff")
                time.sleep(.01)
        return chunks

    return respond


def measure(folder: Path, policy: str, delay: float = 2.0, live: bool = False, scoped_service: bool = False):
    workspace = RunWorkspace.at(folder / "workspace")
    shutil.copytree(CASE / "checks", workspace.root / "checks")
    (workspace.root / "boot-delay.txt").write_text(str(delay), encoding="utf-8")
    tools = build()
    workflow = WorkflowDef.load(CASE / "workflow.json", known_tools=set(tools))
    stages = ("用 run_checks 分别调用 checks/verify.py 的 source 和 service 模式。"
              "source 检查传 candidate_files=[\"source.json\"]，service 无需候选声明。")
    if scoped_service:
        scaffold = workflow.workers["scaffold"]
        scaffold.check_scope = SERVICE_SCOPE
        scaffold.scope.append("service.ready")
        scaffold.command_scope = parse_command_scope([
            stage_command("source"), {"command": stage_command("service"), "outputs": ["service.ready"]},
        ])
        stages = ("按模板提供的参数数组用 bash 执行 source 检查与 service 启动。"
                  "service 只启动一次。启动成功后用 run_checks({}) 执行冻结的只读复验。")
    task = TASK.replace("{{SCAFFOLD_CHECKS}}", stages).strip() + "\n本轮规则：" + POLICIES[policy]
    if live:
        provider, default_model = make_provider()
        model = os.environ.get("FORCHAT_MODEL") or default_model
    else:
        provider, model = FakeProvider([]), "fake"
    runtime = Runtime(workflow, provider, folder / "run", model=model, external_tools=tools,
                      workspace=workspace, guard=Policy(workspace.root).check)
    if not live:
        runtime.provider = FakeProvider(_scripted(runtime, policy, scoped_service))
    root = runtime.start(task)
    events = runtime.log.read()
    ids = {worker.id: worker.template for worker in runtime.workers.values()}
    start = next(e["ts"] for e in events if e["type"] == "worker_started" and e["worker_id"] == root.id)

    def moment(test):
        return next((round(e["ts"] - start, 3) for e in events if test(e)), None)

    results = stage_results(runtime.log)

    def first(mode):
        return round(results[mode][0] - start, 3) if results[mode] else None

    stage = {"code": first("source"), "service": first("service"), "page_accepted": first("page")}
    summary = {
        "model": model, "policy": policy, "scoped_service": scoped_service,
        "boot_delay_seconds": delay, "stage_seconds": stage,
        "startup_runs": len(results["service"]),
        "service_verified_seconds": first("service_check"),
        "scaffold_status": next((w.status for w in runtime.workers.values() if w.template == "scaffold"), None),
        "page_started_seconds": moment(lambda e: e["type"] == "worker_started" and ids[e["worker_id"]] == "page"),
        "early_handoff_seconds": moment(lambda e: e["type"] == "worker_message_queued" and e["worker_id"] == root.id
                                        and "代码就绪" in str(e.get("text", ""))),
        "pinned_page_dispatch": any(
            any(item.get("template") == "page" and any(isinstance(ref, dict) and ref.get("path") == "source.json"
                for ref in item.get("required_inputs", [])) for item in (
                e["arguments"].get("children", [e["arguments"]]) if isinstance(e.get("arguments"), dict) else []))
            for e in runtime.log.iter_events("tools")
            if e["type"] == "tool_call" and e.get("tool") in {"spawn", "spawn_batch"}
        ),
        "missing_reference_blocked": any(e["type"] == "spawn_rejected" and e.get("path") == "reference.txt" for e in events),
        "visual_worker_created": "visual" in ids.values(),
        "page_sha256": hashlib.sha256((workspace.root / "page.json").read_bytes()).hexdigest()
        if (workspace.root / "page.json").is_file() else None,
        "root_verdict": root.report.verdict, "elapsed": events[-1].get("elapsed"),
        "provider_errors": [e["error"] for e in events if e["type"] == "worker_error"],
    }
    (folder / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--delay", type=float, default=2)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--scoped-service", action="store_true")
    args = parser.parse_args()
    for policy in ("terminal", "early"):
        print(json.dumps(measure(args.output / policy, policy, args.delay, args.live, args.scoped_service),
                         ensure_ascii=False), flush=True)
