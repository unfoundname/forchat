"""Stage pinned ForChat project deliveries and an intentional failed-motion control."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from forchat.check_evidence import candidate_fingerprints, check_baseline, file_fingerprints
from forchat.check_specs import check_scope_problem


PACKAGE = Path(__file__).resolve().parent
STATIC_CHECK = PACKAGE.parent / "frontend-reconstruction" / "cases" / "team" / "seed" / "browser_acceptance.py"
GUIDE_SPEC = "guide-spec.md"
GUIDE_CHECK = "guide_acceptance.py"
INDEX = "index.html"
STYLE = "guide.css"
SCRIPT = "guide.js"
DISPATCH = "dispatch.json"
FIXTURES = PACKAGE / "fixtures"


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def pin(workspace: Path, paths) -> list[dict[str, str]]:
    records = file_fingerprints(workspace, list(dict.fromkeys(paths)))
    if records is None:
        raise ValueError(f"无法冻结工作区文件 {paths}")
    return [{"path": path, "sha256": digest} for path, digest in records.items()]


def copy_inputs(source: Path, target: Path, relatives) -> None:
    for name in dict.fromkeys(relatives):
        path = Path(name)
        origin = (source / path).resolve(strict=True)
        if path.is_absolute() or ".." in path.parts or not origin.is_relative_to(source) or not origin.is_file():
            raise ValueError(f"无效的项目输入文件 {name}")
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origin, destination)


def stage_previous(workspace: Path, source: Path, kind: str) -> tuple[list[str], list[dict]]:
    source = source.resolve(strict=True)
    previous = read_json(source / "intake.json")["acceptance"]
    if invalid := check_scope_problem(previous):
        raise ValueError(f"源工作区 {source} 的验收声明无效 {invalid}")
    checks = previous["checks"]
    expected_script = "acceptance.py" if kind == "python" else "browser_acceptance.py"
    if len(checks) != 1 or checks[0]["script"] != expected_script:
        raise ValueError(f"源工作区 {source} 缺少 {expected_script}")
    candidates = previous["candidate_files"]
    references = previous["baseline_files"]
    baseline = check_baseline(source, checks, references, previous["timeout_seconds"])
    fingerprints = candidate_fingerprints(source, candidates)
    delivery = read_json(source / "delivery.json")
    if not baseline or not fingerprints or delivery != {"baseline": baseline, "files": fingerprints}:
        raise ValueError(f"源工作区 {source} 的实际文件与已验收交付不匹配")
    copy_inputs(source, workspace, [*candidates, *references, expected_script])
    staged_baseline = check_baseline(workspace, checks, references, previous["timeout_seconds"])
    if staged_baseline != baseline or candidate_fingerprints(workspace, candidates) != fingerprints:
        raise ValueError(f"源工作区 {source} 在复制期间发生变化")
    # Runtime assets from the prior fixture are part of this delivery and remain pinned.
    assets = [name for name in references if name != "spec.md"]
    if kind == "static" and (source / "media/SOURCES.md").is_file():
        copy_inputs(source, workspace, ["media/SOURCES.md"])
        assets.append("media/SOURCES.md")
    return list(dict.fromkeys([*candidates, *assets])), checks


def stage_standalone(workspace: Path, broken: bool) -> list[str]:
    shutil.copy2(STATIC_CHECK, workspace / STATIC_CHECK.name)
    shutil.copy2(FIXTURES / "standalone.html", workspace / INDEX)
    if broken:
        index = workspace / INDEX
        html = index.read_text(encoding="utf-8").replace(
            "</head>", '  <link rel="stylesheet" href="guide.css">\n  <script src="guide.js" defer></script>\n</head>',
        )
        index.write_text(html, encoding="utf-8")
        shutil.copy2(FIXTURES / "jump.css", workspace / STYLE)
        shutil.copy2(FIXTURES / "jump.js", workspace / SCRIPT)
    return [INDEX]


def guide_jobs(workspace: Path, style_input: str | None):
    design_inputs = [GUIDE_SPEC, INDEX] + ([style_input] if style_input else [])
    assignments = (
        ([GUIDE_SPEC], [SCRIPT], "实现导览 DOM、按钮、ARIA 状态、焦点管理和键盘交互，只写 guide.js。"),
        (design_inputs, [STYLE, INDEX], "实现导览抽屉的样式和开关过渡，只写 guide.css，并在现有 index.html 增加两个资源引用。"),
    )
    return [{
        "template": "implementation",
        "task": f"阅读 {GUIDE_SPEC}。{task} 不改变现有页面功能。用 report 引用分配的文件。",
        "paths": list(dict.fromkeys([*inputs, *outputs])),
        "required_inputs": pin(workspace, inputs),
        "required_outputs": outputs,
        "report_required_outputs": True,
        "require_output_changes": True,
    } for inputs, outputs, task in assignments]


def stage_project(stage: Path, project_id: str, kind: str, source: Path | None, *, broken=False):
    from forchat.run_batch import tree_sha256

    relative = f"seeds/{project_id}"
    workspace = stage / relative
    workspace.mkdir(parents=True)
    if source is None:
        existing, old_checks = stage_standalone(workspace, broken), []
        style_input = None
    else:
        existing, old_checks = stage_previous(workspace, source, kind)
        style_input = "style.css" if kind == "python" else "theme.css"
    shutil.copy2(FIXTURES / GUIDE_SPEC, workspace / GUIDE_SPEC)
    shutil.copy2(PACKAGE / "checks" / GUIDE_CHECK, workspace / GUIDE_CHECK)
    dispatch = {}
    if not broken:
        write_json(workspace / DISPATCH, guide_jobs(workspace, style_input))
        dispatch["manifest"] = pin(workspace, [DISPATCH])[0]
    candidates = list(dict.fromkeys([*existing, STYLE, SCRIPT]))
    unchanged = candidates if broken else [name for name in existing if name != INDEX]
    launcher = "acceptance.py" if kind == "python" else "browser_acceptance.py"
    references = [GUIDE_SPEC, launcher, *unchanged]
    if (workspace / "spec.md").is_file():
        references.append("spec.md")
    checks = [*old_checks, {"name": "导览抽屉双视口动效与可访问性", "script": GUIDE_CHECK, "args": [kind]}]
    write_json(workspace / "intake.json", {
        **dispatch,
        "outputs": candidates,
        "release_only": broken,
        "launch": {"kind": kind},
        "release_inputs": pin(workspace, unchanged),
        "acceptance_inputs": pin(workspace, [*references, GUIDE_CHECK]),
        "acceptance": {
            "checks": checks,
            "candidate_files": candidates,
            "baseline_files": references,
            "timeout_seconds": 120,
        },
    })
    return {
        "id": project_id,
        "goal": "按冻结规格与验收声明交付可启动页面。凭有效回执放行整合。",
        "seed": {"path": relative, "sha256": tree_sha256(workspace)},
    }


def prepare(stage: Path, *, conduit: Path | None = None, catalog: Path | None = None, offline=False) -> Path:
    from forchat.run_batch import tree_sha256

    if not (offline or conduit or catalog):
        raise ValueError("请提供已验收工作区，或选择 --offline")
    stage = stage.resolve()
    stage.mkdir(parents=True)
    workflow = stage / "workflow"
    workflow.mkdir()
    shutil.copy2(PACKAGE / "workflow.json", workflow / "workflow.json")
    shutil.copytree(PACKAGE / "prompts", workflow / "prompts")
    projects = []
    if conduit:
        projects.append(stage_project(stage, "conduit-guide", "python", conduit))
    if catalog:
        projects.append(stage_project(stage, "catalog-guide", "static", catalog))
    if offline:
        projects.append(stage_project(stage, "standalone-guide", "static", None))
    projects.append(stage_project(stage, "jump-control", "static", None, broken=True))
    manifest = stage / "batch.json"
    write_json(manifest, {
        "version": 1,
        "workflow": {"path": "workflow", "sha256": tree_sha256(workflow)},
        "publication": {"template": "integration", "manifest": "delivery.json"},
        "projects": projects,
    })
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="new batch directory")
    parser.add_argument("--conduit", type=Path, help="workspace of a passed Conduit delivery")
    parser.add_argument("--catalog", type=Path, help="workspace of a passed catalog delivery")
    parser.add_argument("--offline", action="store_true", help="stage a small standalone implementation task")
    args = parser.parse_args()
    print(prepare(args.stage, conduit=args.conduit, catalog=args.catalog, offline=args.offline))


if __name__ == "__main__":
    main()
