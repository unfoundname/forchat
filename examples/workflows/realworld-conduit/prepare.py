"""Stage the pinned Conduit specification and tests for a ForChat run."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from forchat.check_evidence import file_fingerprints


PACKAGE = Path(__file__).resolve().parent
JOBS = {
    "data": (["schema.sql", "seed.sql"], "实现 SQLite 表结构、索引与三篇原创种子文章。"),
    "api": (["server.py", "api.py"], "实现完整 HTTP/JSON API、持久化与同源文件服务。"),
    "frontend": (["index.html", "style.css", "app.js"], "实现可实际注册、发文和互动的响应式浏览器页面。"),
}


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def pin(workspace: Path, paths: list[str]) -> list[dict]:
    fingerprints = file_fingerprints(workspace, paths)
    if fingerprints is None:
        raise ValueError(f"Missing workflow inputs: {paths}")
    return [{"path": path, "sha256": digest} for path, digest in fingerprints.items()]


def prepare(stage: Path) -> Path:
    stage = stage.resolve()
    stage.mkdir(parents=True)
    shutil.copy2(PACKAGE / "workflow.json", stage / "workflow.json")
    shutil.copytree(PACKAGE / "prompts", stage / "prompts")
    workspace = stage / "workspace"
    shutil.copytree(PACKAGE / "seed", workspace)
    sources = pin(workspace, ["spec.md"])
    dispatch = [{
        "template": role,
        "task": f"阅读 spec.md。{task} 交付后用 report 引用这里分配的文件。",
        "paths": ["spec.md", *outputs],
        "required_inputs": sources,
        "required_outputs": outputs,
        "report_required_outputs": True,
        "require_output_changes": True,
    } for role, (outputs, task) in JOBS.items()]
    write_json(workspace / "dispatch.json", dispatch)
    outputs = [output for paths, _ in JOBS.values() for output in paths]
    write_json(workspace / "intake.json", {
        "manifest": pin(workspace, ["dispatch.json"])[0],
        "outputs": outputs,
        "acceptance_inputs": pin(workspace, ["spec.md", "acceptance.py"]),
        "acceptance": {
            "checks": [{"name": "本地 API、数据重启和双视口注册发文", "script": "acceptance.py"}],
            "candidate_files": outputs,
            "baseline_files": ["spec.md"],
            "timeout_seconds": 120,
        },
    })
    return stage / "workflow.json"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="A new directory for the staged run package")
    print(prepare(parser.parse_args().stage))
