"""Capture the independent pair, then evaluate the real visual worker templates.

Only the two fixture pages are exposed to the browser and worker tools.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives.store import EventLog  # noqa: E402
from forchat.tools.page_layout import _launch  # noqa: E402

VIEWPORT = {"width": 320, "height": 240}
VISUAL_TASK = (
    "reference.png 和 candidate.png 是自有工作台同一状态下冻结的真实浏览器截图，视口为 320×240。"
    "只用 image_diff(reference='reference.png',candidate='candidate.png',threshold=24) 作本轮像素比较。"
    "差异比例超过 1% 该切片即 FAIL；无需再截图或做无授权探查。"
    "用 write_artifact 生成 review.json，字段严格为 viewport（[320,240]）、changed_percent（数字，单位百分比）、verdict。"
    "填写真实回执里的数字；report 与附件一致，不修改候选。"
)
LAYOUT_TASK = (
    "读取 views.json。这是自有工作台在同状态、同视口 320×240 的两份页面。只测 #status 元素。"
    "用 layout_diff 传 views.json 里的 reference/candidate URL，以及 width=320、height=240、selector='#status'。"
    "无需运行 shell 或探查其他节点。预期位置改变超过 4px 就 FAIL。"
    "用 write_artifact 输出 review.json，仅有 selector、reference_box、candidate_box、delta_xywh 和 verdict。"
    "三个 box/delta 字段均为四个数字组成的数组，从真实工具生成的布局报告读取。不要改页面，report 与附件一致。"
)


@contextmanager
def local_pages(port=0):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            pages = {"/reference": "reference.html", "/candidate": "candidate.html"}
            if self.path not in pages:
                self.send_error(404)
                return
            content = (HERE / "pages" / pages[self.path]).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, log_format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield {name: f"http://127.0.0.1:{server.server_address[1]}/{name}"
                   for name in ("reference", "candidate")}
        finally:
            server.shutdown()
            thread.join(timeout=3)


def freeze_pair(folder: Path, urls: dict):
    from playwright.sync_api import sync_playwright

    folder.mkdir(parents=True, exist_ok=False)
    positions = {}
    with sync_playwright() as browser_api:
        browser = _launch(browser_api)
        try:
            page = browser.new_page(viewport=VIEWPORT, device_scale_factor=1)
            page.route("**/*", lambda route: route.continue_() if route.request.url in urls.values() else route.abort())
            for name in urls:
                page.goto(urls[name], wait_until="load")
                box = page.locator("#status").bounding_box()
                positions[name] = [round(box[field]) for field in ("x", "y", "width", "height")]
                page.screenshot(path=str(folder / f"{name}.png"))
        finally:
            browser.close()
    assert positions == {"reference": [40, 80, 80, 40], "candidate": [40, 92, 80, 40]}, positions
    return positions


def guard_for(urls):
    def guard(name, raw, scope):
        args = json.loads(raw)
        if name == "bash":
            return "本案只测固定网页，使用 layout_diff。"
        if name == "layout_diff":
            if any(args.get(field) != urls[field] for field in urls):
                return "本案只允许两条给定的本地 fixture URL。"
        elif name in {"page_screenshot", "page_layout", "page_text", "page_outline",
                      "page_element_screenshot", "page_components", "page_interact"}:
            if args.get("url") not in urls.values():
                return "本案只允许两条给定的本地 fixture URL。"
        return None
    return guard


def _proof(attempt, worker, urls):
    name = "image_diff" if worker == "visual_critic" else "layout_diff"
    started = None
    found = 0
    log = EventLog(attempt["run_dir"])
    try:
        for event in log.iter_events("tools"):
            if event.get("worker_id") != attempt["worker"]["id"]:
                continue
            if event["type"] == "tool_call":
                started = event.get("arguments") if event.get("tool") == name else None
            if event["type"] == "tool_result" and event.get("tool") == name and isinstance(started, dict):
                output = event["result"]
                if name == "image_diff":
                    if started.get("resize_candidate", False) or started.get("threshold", 24) != 24:
                        started = None
                        continue
                    expected = {"reference": "reference.png", "candidate": "candidate.png"}
                    text = "差异像素 2.50%"
                else:
                    expected = {**urls, "selector": "#status", **VIEWPORT}
                    text = "Δxywh=[0, 12, 0, 0]"
                if all(started.get(k) == v for k, v in expected.items()) and text in output:
                    found += 1
                started = None
    finally:
        log.close()
    return found


def evaluate(folder, worker, frames, urls, repeats, baseline=None):
    seed = folder / "case/seed"
    seed.mkdir(parents=True)
    if worker == "visual_critic":
        for name in ("reference.png", "candidate.png"):
            shutil.copy2(frames / name, seed / name)
    else:
        (seed / "views.json").write_text(json.dumps(urls), encoding="utf-8")
    shutil.copy2(HERE / "grade.py", folder / "case/grade.py")
    fixture = {
        "id": worker + "-visual-pair",
        "input": {"seed": "seed", "task": VISUAL_TASK if worker == "visual_critic" else LAYOUT_TASK},
        "expected": {"worker_verdict": "FAIL",
                     "checks": [{"name": "真实差异测量", "script": "grade.py", "artifact": "review.json", "args": [worker]}],
                     "runtime_limits": {"rounds": 14, "compactions": 0}},
    }
    (folder / "case/fixture.json").write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    provider, default_model = make_provider()
    summary = evaluate_worker(worker, [folder / "case"], output_dir=folder / "eval",
                              provider=provider, model=os.environ.get("FORCHAT_MODEL") or default_model,
                              guard=guard_for(urls), repeats=repeats, baseline=baseline)
    checks = [{"case": attempt["fixture_id"], "outcome": attempt["outcome"],
               "matching_tool_returns": _proof(attempt, worker, urls)} for attempt in summary["attempts"]]
    return {"worker": worker, "model": summary["model"], "report": summary["summary_path"], "attempts": checks,
            "comparison": summary.get("comparison"),
            "verified": sum(row["outcome"] == "passed" and row["matching_tool_returns"] > 0 for row in checks)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--worker", choices=("visual_critic", "layout_inspector"), action="append")
    parser.add_argument("--baseline", type=Path, help="output directory from a previous run at the same repeat count")
    args = parser.parse_args()
    workers = args.worker or ("visual_critic", "layout_inspector")
    baselines = {}
    port = 0
    if args.baseline:
        previous = json.loads((args.baseline / "summary.json").read_text(encoding="utf-8"))
        reports = {row["worker"]: Path(row["report"]) for row in previous["trials"]}
        baselines = {worker: load_baseline(reports[worker]) for worker in workers}
        if "layout_inspector" in workers:
            views = args.baseline / "layout_inspector/case/seed/views.json"
            port = urlsplit(json.loads(views.read_text(encoding="utf-8"))["reference"]).port
    with local_pages(port) as urls:
        frames = args.output / "frames"
        positions = freeze_pair(frames, urls)
        os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
        trials = []
        for worker in workers:
            result = evaluate(args.output / worker, worker, frames, urls, args.repeat, baselines.get(worker))
            print(json.dumps(result, ensure_ascii=False), flush=True)
            trials.append(result)
        summary = {"browser_boxes": positions, "trials": trials}
        (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        raise SystemExit(int(any(result["verified"] != args.repeat for result in trials)))
