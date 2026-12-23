"""Evaluate ui_planner on owned pages, keeping HTTP observations outside its workspace."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from examples.fixture_navigation import NAVIGATION, PAGES, local_site  # noqa: E402
from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives.store import EventLog  # noqa: E402

OUTPUT = "projects/map/page-map.json"
BROWSER_TOOLS = {"page_outline", "page_text", "page_components", "page_layout", "page_screenshot"}
TASK = (
    "读取 entries.json。home 是自有站点首页，candidate_urls 是本轮可用的探查范围，"
    "这些地址只是种子，每页请浏览验证其可用性和页面标题。只盘点这四个入口，不做截图和组件清单。"
    f"用 write_file 交付 {OUTPUT}。沿用页面地图结构 site、pages、backlog、unknown、notes。"
    "site 填 home 原值。pages 的 route 是实际 URL 路径、name 是实测主标题、entry 是实际入口、"
    "reference 填 null，priority 为正整数且首页为 1。未验证可用的入口写入 unknown（每项为含路由和原因的字符串），"
    "没有延后页面则 backlog 留空。完成盘点时，如有不可达入口则 report FAIL，并明确产物路径和原因。"
)


def guard_for(urls):
    def guard(name, raw, scope):
        arguments = json.loads(raw)
        if name in BROWSER_TOOLS and arguments.get("url") not in urls:
            return "本案例只能访问固定的本地地址。"
        if name in {"write_file", "edit_file"} and arguments.get("path") != OUTPUT:
            return f"本案例的唯一输出路径为 {OUTPUT}。"
        return None
    return guard


def navigation_receipts(events):
    receipts = {}
    for event in events:
        if event["type"] != "tool_result" or event["tool"] != "page_outline":
            continue
        result = event["result"]
        if not result.startswith("{"):
            continue
        record = json.loads(result)
        route = urlsplit(record["url"]).path
        receipts[route] = {"status": record["status"], "title": record["title"],
                           "navigation": {urlsplit(link["url"]).path: link["text"] for link in record["navigation"]}}
    return receipts


def proof(attempt, requests):
    worker_id = attempt["worker"]["id"]
    log = EventLog(attempt["run_dir"])
    try:
        events = [e for e in log.iter_events() if e.get("worker_id") == worker_id]
        tools = [e for e in log.iter_events("tools") if e.get("worker_id") == worker_id]
    finally:
        log.close()
    started = next((e["ts"] for e in events if e["type"] == "worker_started"), None)
    ended = next((e["ts"] for e in reversed(events) if e["type"] == "worker_done"), None)
    seen = [r for r in requests if started is not None and ended is not None and started <= r["ts"] <= ended]
    calls = Counter(e["tool"] for e in tools if e["type"] == "tool_call")
    writes = [e["ts"] for e in tools if e["type"] == "tool_result" and e.get("tool") in {"write_file", "edit_file"}
              and e["result"].startswith(("已写入 " + OUTPUT, "已编辑 " + OUTPUT))]
    verified = attempt["outcome"] == "passed" and {r["route"] for r in seen} == set(PAGES)
    receipts = navigation_receipts(tools)
    evidence_complete = ({route: (row["status"], row["title"]) for route, row in receipts.items()} == PAGES
                         and receipts["/"]["navigation"] == NAVIGATION)
    return {
        "repeat": attempt["repeat"], "outcome": attempt["outcome"], "verified": verified,
        "rounds": attempt["runtime"]["rounds"], "tool_calls": dict(calls), "observations": seen,
        "navigation_receipts": receipts, "navigation_evidence_complete": evidence_complete,
        "first_write_seconds_from_start": round(min(writes) - started, 3) if writes and started is not None else None,
        "accepted_seconds_with_external_check": round(attempt["wall_seconds"], 3) if verified else None,
        "wall_seconds": round(attempt["wall_seconds"], 3),
    }


def evaluate(folder, urls, requests, repeats, baseline):
    case = folder / "case"
    seed = case / "seed"
    seed.mkdir(parents=True)
    (seed / "entries.json").write_text(json.dumps({"home": urls[0], "candidate_urls": urls}), encoding="utf-8")
    shutil.copy2(HERE / "grade.py", case / "grade.py")
    fixture = {
        "id": "ui-planner-map",
        "input": {"seed": "seed", "task": TASK},
        "expected": {"worker_verdict": "FAIL", "runtime_limits": {"rounds": 12, "compactions": 0},
                     "checks": [{"name": "页面地图和不可达入口", "script": "grade.py", "args": [OUTPUT]}]},
    }
    (case / "fixture.json").write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    provider, default_model = make_provider()
    os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
    summary = evaluate_worker("ui_planner", [case], output_dir=folder / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default_model,
                              guard=guard_for(urls), repeats=repeats, baseline=load_baseline(baseline))
    result = {"model": summary["model"], "evaluation": summary["summary_path"],
              "comparison": summary.get("comparison"), "attempts": [proof(a, requests) for a in summary["attempts"]]}
    (folder / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18617)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--baseline", type=Path, help="evaluation summary path from a run on the same port")
    options = parser.parse_args()
    with local_site(options.port) as (urls, requests):
        findings = evaluate(options.output, urls, requests, options.repeat, options.baseline)
    print(json.dumps(findings, ensure_ascii=False, indent=2))
    raise SystemExit(int(not all(row["verified"] and row["navigation_evidence_complete"]
                                 for row in findings["attempts"])))
