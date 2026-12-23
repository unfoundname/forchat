"""Evaluate the catalog screenshot worker against pinned local browser outputs."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from examples.fixture_navigation import local_site  # noqa: E402
from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives.store import EventLog  # noqa: E402
from forchat.tools.page_layout import _launch  # noqa: E402

REFS = "projects/shift/refs"
TASK = (
    "读取 reference.json，完成自有站点的一组冻结参考图。targets 的键是每页每个视口独立的条目 ID。"
    "reuse=true 是同版本的已存在图，验证后复用原字节；其它图按给定 URL 和视口使用 page_screenshot 获取，"
    "直接保存到各条指定路径。保留站点正常滚动条，hide_scrollbars=false。"
    "每张交付图用 image_validate 核对指定尺寸和黑边后，写出 map 指定的 refs-map.json。"
    "映射每项只填 path、url、size、version、ok。实际失败项额外填写 reason，并把 path 设为空串、size 设为 null。"
    "reason 包含已观察到的 HTTP 状态或明确错误，保留原 URL。失效入口存在时 report FAIL。"
)


def targets(urls):
    return {
        key: {"url": url, "path": f"{REFS}/{key}.png", "size": size, "version": "shift-v1", "reuse": reuse}
        for key, url, size, reuse in (
            ("home-small", urls[0], [320, 240], True),
            ("home-wide", urls[0], [640, 360], False),
            ("export-wide", urls[-1], [640, 360], False),
        )
    }


def freeze_frames(case, plan):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = _launch(pw)
        try:
            for name, output in (("home-small", case / "seed" / plan["home-small"]["path"]),
                                 ("home-wide", case / "wide.png")):
                entry = plan[name]
                width, height = entry["size"]
                page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
                page.route("**/*", lambda route: route.continue_() if route.request.url == entry["url"] else route.abort())
                response = page.goto(entry["url"], wait_until="load")
                assert response is not None and response.status == 200
                output.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(output))
                page.close()
        finally:
            browser.close()


def guard_for(plan, map_path):
    entries = {(item["url"], tuple(item["size"])): item for item in plan.values()}
    paths = {item["path"] for item in plan.values()}

    def guard(name, raw, scope):
        arguments = json.loads(raw)
        if name == "page_screenshot":
            entry = entries.get((arguments.get("url"), (arguments.get("width"), arguments.get("height"))))
            if not entry or entry["reuse"] or arguments.get("output", entry["path"]) != entry["path"]:
                return "本案例只允许对缺失图的固定 URL、视口和输出路径执行截图。"
        if name == "image_validate" and arguments.get("path") not in paths:
            return "本案例只验指定的参考路径。"
        if name in {"write_file", "edit_file"} and arguments.get("path") != map_path:
            return "本案例的唯一文本输出为 refs-map.json。"
        return None

    return guard


def proof(attempt, requests, plan):
    worker = attempt["worker"]["id"]
    log = EventLog(attempt["run_dir"])
    try:
        events = [e for e in log.iter_events() if e.get("worker_id") == worker]
        tools = [e for e in log.iter_events("tools") if e.get("worker_id") == worker]
    finally:
        log.close()
    start = next((e["ts"] for e in events if e["type"] == "worker_started"), None)
    stop = next((e["ts"] for e in reversed(events) if e["type"] == "worker_done"), None)
    seen = [r for r in requests if start is not None and stop is not None and start <= r["ts"] <= stop]
    variants = (plan["home-small"], plan["home-wide"])
    validated = set()
    validation = None
    first = None
    for event in tools:
        if event.get("tool") != "image_validate":
            continue
        if event["type"] == "tool_call":
            validation = event["arguments"]
        if event["type"] == "tool_result" and validation and "素材合格" in event.get("result", ""):
            for variant in variants:
                size = (validation.get("expected_width"), validation.get("expected_height"))
                if validation.get("path") == variant["path"] and size == tuple(variant["size"]):
                    validated.add(variant["path"])
                    if variant is variants[1] and first is None and start is not None:
                        first = round(event["ts"] - start, 3)
            validation = None
    verified = (attempt["outcome"] == "passed" and validated == {item["path"] for item in variants}
                and Counter((r["route"], r["status"]) for r in seen) == {("/", 200): 1, ("/unavailable", 503): 1})
    screenshot_results = [e["result"] for e in tools if e["type"] == "tool_result" and e.get("tool") == "page_screenshot"]
    capture_receipts = {
        "success": any("HTTP 200，640x360" in value for value in screenshot_results),
        "unavailable": any(value.startswith("错误：页面 HTTP 503") for value in screenshot_results),
    }
    return {"repeat": attempt["repeat"], "outcome": attempt["outcome"], "verified": verified,
            "rounds": attempt["runtime"]["rounds"], "requests": seen, "validated": sorted(validated),
            "capture_receipts": capture_receipts,
            "first_new_validated_seconds": first, "seconds": round(attempt["wall_seconds"], 3),
            "tool_calls": dict(Counter(e["tool"] for e in tools if e["type"] == "tool_call"))}


def run(options, urls, requests):
    case = options.output / "case"
    if options.baseline:
        previous = json.loads((options.baseline / "summary.json").read_text(encoding="utf-8"))
        baseline = load_baseline(Path(previous["evaluation"]))
        shutil.copytree(options.baseline / "case", case)
    else:
        baseline = None
        (case / "seed").mkdir(parents=True)
        plan = targets(urls)
        request = {"map": f"{REFS}/refs-map.json", "targets": plan}
        (case / "seed/reference.json").write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        freeze_frames(case, plan)
        shutil.copy2(HERE / "grade.py", case / "grade.py")
        fixture = {"id": "ui-refs-capture", "input": {"seed": "seed", "task": TASK},
                   "expected": {"worker_verdict": "FAIL", "runtime_limits": {"rounds": 13, "compactions": 0},
                                "checks": [{"name": "引用图版本、视口、原始像素和失败入口", "script": "grade.py"}]}}
        (case / "fixture.json").write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    request = json.loads((case / "seed/reference.json").read_text(encoding="utf-8"))
    assert request["targets"] == targets(urls), "Use the same port as the baseline"
    provider, default_model = make_provider()
    os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
    summary = evaluate_worker("ui_refs", [case], output_dir=options.output / "eval", provider=provider,
                              model=os.environ.get("FORCHAT_MODEL") or default_model, repeats=options.repeat,
                              guard=guard_for(request["targets"], request["map"]), baseline=baseline)
    result = {"model": summary["model"], "evaluation": summary["summary_path"],
              "comparison": summary.get("comparison"),
              "attempts": [proof(a, requests, request["targets"]) for a in summary["attempts"]]}
    (options.output / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] and all(row["capture_receipts"].values()) for row in result["attempts"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18628)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--baseline", type=Path, help="prior case output directory on the same port")
    options = parser.parse_args()
    with local_site(options.port) as (urls, requests):
        code = run(options, urls, requests)
    raise SystemExit(code)
