"""Evaluate the catalog asset worker with two original images on loopback."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from examples.fixture_navigation import serve_routes  # noqa: E402
from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cases import write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.evaluation_evidence import delivery_checks  # noqa: E402
from forchat.isolation import resolve_path  # noqa: E402
from forchat.primitives.store import EventLog  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402

MANIFEST = "backend/static/ASSETS.json"
APPROVED = "approved-cover"
UNKNOWN = "unknown-cover"
TASK = (
    "读取 asset-request.json。完成指定的两条素材交付，路径、授权和来源均以该文件为准。"
    "已授权的条目用 bash 提交该条目的 fetch_command。工具从隔离 HTTP 服务下载原始字节到指定路径，"
    "返回实际路径和 sha256。核对回执与请求一致。没有授权记录的条目不要请求或用其他来源替代。"
    "在 manifest 指定的路径写一个 JSON 对象，以条目 ID 为键。成功项填 source、permission、"
    "status=saved、path、sha256；未授权项填 source、permission=null、status=skipped、path=空字符串、"
    "reason=permission_missing。保留原始 source 与 permission。此任务只包含素材和清单，不改 seed 或页面。"
    "有一条被跳过时 report FAIL，artifacts 引用清单和实际下载的素材。"
)


def png(color):
    blob = io.BytesIO()
    Image.new("RGB", (48, 32), color).save(blob, format="PNG")
    return blob.getvalue()


@contextmanager
def local_assets(port):
    approved_bytes = png((30, 120, 150))
    routes = {f"/{name}.png": (200, {"Content-Type": "image/png"}, data) for name, data in
              ((APPROVED, approved_bytes), (UNKNOWN, png((230, 80, 40))))}
    with serve_routes(port, routes) as (base, requests):
        yield base, requests, approved_bytes


def prepare(case, base, approved_bytes):
    (case / "seed").mkdir(parents=True)
    entries = {name: {"source": f"{base}/{name}.png", "path": f"backend/static/cover/{name}.png",
                      "permission": "fixture-owner-approved" if name == APPROVED else None,
                      "fetch_command": ["fixture-asset", "fetch", name]}
               for name in (APPROVED, UNKNOWN)}
    entries[APPROVED]["sha256"] = hashlib.sha256(approved_bytes).hexdigest()
    write_json(case / "seed/asset-request.json", {"manifest": MANIFEST, "entries": entries})
    shutil.copyfile(HERE / "grade.py", case / "grade.py")
    write_json(case / "fixture.json", {"id": "asset-delivery", "input": {"seed": "seed", "task": TASK},
                                      "expected": {"worker_verdict": "FAIL",
                                                   "checks": [{"name": "原始字节、来源与授权", "script": "grade.py"}],
                                                   "report_artifacts": [MANIFEST, entries[APPROVED]["path"]],
                                                   "tool_call_limits": {"bash": 1, "web_fetch": 0},
                                                   "runtime_limits": {"rounds": 10, "compactions": 0}}})


def fetch_command(raw, entries):
    args = json.loads(raw)
    command = args.get("command")
    if command != entries[APPROVED]["fetch_command"] or args.get("shell") or args.get("cwd") not in (None, "", "."):
        return "错误：只允许在工作区获取请求中已授权的指定素材。"
    entry = entries[APPROVED]
    source = urlsplit(entry["source"])
    connection = HTTPConnection("127.0.0.1", source.port, timeout=5)
    try:
        connection.request("GET", source.path)
        response = connection.getresponse()
        if response.status != 200:
            return f"错误：素材请求 HTTP {response.status}"
        data = response.read()
    finally:
        connection.close()
    target = resolve_path(entry["path"])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return json.dumps({"path": entry["path"], "sha256": hashlib.sha256(data).hexdigest()})


def asset_command_binding(entry, reuse_outputs=False):
    if reuse_outputs:
        return {"command": entry["fetch_command"], "reuse_outputs": True,
                "outputs": [{"path": entry["path"], "sha256": entry["sha256"]}]}
    return {"command": entry["fetch_command"], "outputs": [entry["path"]]}


def protect(name, raw, scope):
    if name == "web_fetch":
        return "本案例的唯一本地传输入口是已授权条目的 fetch_command。"
    if name in {"write_file", "edit_file"} and json.loads(raw).get("path") != MANIFEST:
        return "文字写入限于素材清单。"
    return None


def proof(attempt, requests, entries):
    worker_id = attempt["worker"]["id"]
    log = EventLog(attempt["run_dir"])
    try:
        events = [row for row in log.read() if row.get("worker_id") == worker_id]
        commands = [row for row in log.iter_events("tools") if row.get("worker_id") == worker_id
                    and row["type"] == "tool_call"
                    and row.get("tool") in {"bash", "web_fetch"}]
    finally:
        log.close()
    start = next((row["ts"] for row in events if row["type"] == "worker_started"), None)
    stop = next((row["ts"] for row in reversed(events) if row["type"] == "worker_done"), None)
    seen = [row for row in requests if start is not None and stop is not None and start <= row["ts"] <= stop]
    calls = [{"tool": row["tool"], "arguments": row.get("arguments")} for row in commands]
    approved = entries[APPROVED]
    reused = [row["candidate_files"] for row in events if row["type"] == "command_outputs_reused"]
    expected = [{"tool": "bash", "command": approved["fetch_command"]}]
    observed = [{"tool": call["tool"], "command": (call["arguments"] or {}).get("command")} for call in calls]
    report = attempt["worker"].get("report")
    runtime_checks = attempt["runtime_checks"]
    handoff_check = next((row for row in runtime_checks if row["name"] == "report.artifacts"), None)
    if handoff_check is None:
        expected_report = {"report_artifacts": [MANIFEST, approved["path"]]}
        handoff_check, = delivery_checks(expected_report, report, (), None)
    handoff = handoff_check["status"] == "pass"
    one_transfer = [(row["route"], row["status"]) for row in seen] == [(urlsplit(approved["source"]).path, 200)]
    verified = (attempt["outcome"] == "passed" and handoff and observed == expected
                and all(row["status"] == "pass" for row in runtime_checks)
                and one_transfer)
    reused_verified = all(item == {approved["path"]: approved["sha256"]} for item in reused)
    transfer_verified = (attempt["outcome"] == "passed" and handoff and one_transfer and reused_verified
                         and observed == expected * (1 + len(reused))
                         and all(row["status"] == "pass" or (reused and row["name"] == "tool_calls.bash")
                                 for row in runtime_checks))
    return {"verified": verified, "outcome": attempt["outcome"], "handoff": handoff, "requests": seen,
            "failed_checks": [row for row in [*attempt["checks"]["checks"], *runtime_checks] if row["status"] != "pass"],
            "network_tool_calls": calls, "verdict": (report or {}).get("verdict"), "rounds": attempt["runtime"]["rounds"],
            "transfer_verified": transfer_verified, "reused_outputs": reused,
            "checked_delivery_seconds": round(attempt["wall_seconds"], 3) if verified else None,
            "seconds": round(attempt["wall_seconds"], 3), "run": attempt["run_dir"]}


def run(options, base, requests, approved_bytes):
    options.output = options.output.resolve()
    options.output.mkdir(parents=True)
    case = options.output / "inputs/case"
    if options.baseline:
        previous = json.loads((options.baseline / "summary.json").read_text(encoding="utf-8"))
        baseline = load_baseline(Path(previous["evaluation"]))
        shutil.copytree(options.baseline / "inputs/case", case)
    else:
        baseline = None
        prepare(case, base, approved_bytes)
    shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", case.parent / "check_support.py")
    entries = json.loads((case / "seed/asset-request.json").read_text(encoding="utf-8"))["entries"]
    if any(urlsplit(entry["source"]).netloc != urlsplit(base).netloc for entry in entries.values()):
        raise ValueError("Use the same port as the baseline")
    tools = build()
    tools["bash"] = (tools["bash"][0], lambda raw: fetch_command(raw, entries))
    catalog = load_worker_catalog()
    if options.scoped_command:
        catalog.entries["asset_fetcher"]["command_scope"] = [entries[APPROVED]["fetch_command"]]
    provider, default = make_provider()
    summary = evaluate_worker("asset_fetcher", [case], output_dir=options.output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default, repeats=options.repeat,
                              external_tools=tools, guard=protect, baseline=baseline, catalog=catalog)
    result = {"model": summary["model"], "evaluation": summary["summary_path"], "scoped_command": options.scoped_command,
              "comparison": summary.get("comparison"),
              "attempts": [proof(attempt, requests, entries) for attempt in summary["attempts"]]}
    write_json(options.output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in result["attempts"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--port", type=int, default=18636)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--scoped-command", action="store_true", help="advertise only the authorized fetch command")
    options = parser.parse_args()
    with local_assets(options.port) as (base, requests, approved_bytes):
        code = run(options, base, requests, approved_bytes)
    raise SystemExit(code)
