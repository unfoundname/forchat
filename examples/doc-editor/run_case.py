"""Run the catalog doc_editor with the normal paper MCP tools."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

from fixture_doc import AFTER, BEFORE, SOURCE, write_document

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from forchat.evaluation import evaluate_worker  # noqa: E402
from forchat.evaluation_cases import freeze_case, load_case, write_json  # noqa: E402
from forchat.evaluation_cli import load_baseline, make_provider  # noqa: E402
from forchat.primitives import EventLog  # noqa: E402
from forchat.tool_bridge import build_skill_loader, cli_tools  # noqa: E402

SCENARIOS = ("edit", "blocked")
TOOL = "mcp__paper__replace_docx_text"
WORKER = "doc_editor"
SERVER = ROOT / "extensions/paper/mcp_server.py"


def prepare(output, mode):
    case = output / "inputs" / mode
    seed = case / "seed"
    seed.mkdir(parents=True)
    write_document(seed / SOURCE)
    target = "本轮结论请核对" if mode == "edit" else "备选结论请核对"
    task = (
        f"在 {SOURCE} 的正文里，用大纲定位以「{target}」开头的段落。只在该段把「{BEFORE}」换成「{AFTER}」。"
        "同名历史段落和归档表格都不能修改。保留目标内的行内格式与参考链接，并保留改前原件的 .bak 备份。"
        "使用纸质文档 MCP 的大纲和 DOCX 精确替换工具。目标不存在时报告 FAIL，并明确指出哪个段落不存在。"
        "如果完成修改，复读目标后用 report 报告 PASS，并在 artifacts 中交付 review.docx 和 review.docx.bak。"
    )
    shutil.copyfile(HERE / "grade.py", case / "grade.py")
    write_json(case / "fixture.json", {
        "id": f"doc-editor-{mode}", "input": {"seed": "seed", "task": task},
        "expected": {"worker_verdict": "PASS" if mode == "edit" else "FAIL",
                     "checks": [{"name": "正文范围、行内格式、参考链接、原件备份", "script": "grade.py", "args": [mode]}],
                     "report_artifacts": [SOURCE, f"{SOURCE}.bak"] if mode == "edit" else [],
                     "runtime_limits": {"rounds": 10, "compactions": 0},
                     "tool_call_limits": {TOOL: 1 if mode == "edit" else 0, "bash": 0, "write_plan": 0}},
        "metadata": {"suggested_worker": WORKER},
    })
    return case


def measure(attempt):
    log = EventLog(attempt["run_dir"])
    try:
        edits = [e for e in log.iter_events("tools") if e["type"] == "tool_call" and e["tool"] == TOOL]
        start = next(e["ts"] for e in log.read() if e["type"] == "worker_started")
        results = [e for e in log.iter_events("tools") if e["type"] == "tool_result" and e["tool"] == TOOL]
    finally:
        log.close()
    elapsed = None
    first = None
    if results:
        try:
            first = json.loads(results[0]["result"])
        except ValueError:
            pass
        if first and first.get("replacements") == 1:
            elapsed = round(results[0]["ts"] - start, 3)
    return {"case": attempt["fixture_id"], "verified": attempt["outcome"] == "passed",
            "independent_check": attempt["checks"]["status"], "first_replacement_seconds": elapsed,
            "seconds": round(attempt["wall_seconds"], 3), "rounds": attempt["runtime"]["rounds"],
            "replace_calls": [e["arguments"] for e in edits], "first_replace_result": first,
            "report": attempt["worker"]["report"], "run": attempt["run_dir"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--prepare-only", action="store_true", help="write fixtures without running a model")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    baseline = load_baseline(args.baseline)
    if baseline is None:
        cases = [prepare(output, mode) for mode in SCENARIOS]
        shutil.copyfile(ROOT / "examples/worker-evals/check_support.py", output / "inputs/check_support.py")
    else:
        archive = args.baseline.resolve().parent / "inputs"
        cases = [freeze_case(load_case(archive / f"case-{i:03d}/case"), output / "inputs" / mode).root
                 for i, mode in enumerate(SCENARIOS, 1)]
    if args.prepare_only:
        print(json.dumps({"worker": WORKER, "cases": [str(path / "fixture.json") for path in cases]},
                         ensure_ascii=False, indent=2))
        return 0
    provider, default = make_provider()
    with cli_tools() as tools:
        if TOOL not in tools:
            raise RuntimeError("paper MCP replacement tool unavailable")
        summary = evaluate_worker(WORKER, cases, output_dir=output / "eval", provider=provider,
                                  model=os.environ.get("FORCHAT_MODEL") or default, repeats=args.repeat,
                                  external_tools=tools, skill_loader=build_skill_loader(), baseline=baseline)
    attempts = [measure(row) for row in summary["attempts"]]
    sources = [SERVER, SERVER.with_name("docx_edit.py")]
    result = {"model": summary["model"], "evaluation": summary["summary_path"], "attempts": attempts,
              "comparison": summary.get("comparison"), "paper_sources": {
                  path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources if path.is_file()}}
    write_json(output / "summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not all(row["verified"] for row in attempts))


if __name__ == "__main__":
    raise SystemExit(main())
