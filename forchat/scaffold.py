"""forchat init：生成一个最小可跑的 workflow 包。"""
from __future__ import annotations

import json
import shutil
from copy import deepcopy
from pathlib import Path

from .workflow_package import SAFE_ID

WORKFLOW = {
    "name": "hello",
    "version": 1,
    "entry": "root",
    "limits": {"max_concurrent": 1, "max_depth": 1, "max_workers": 2,
               "max_wall_seconds": 300, "shared_workspace": True},
    "workers": {
        "root": {
            "role_file": "prompts/root.md",
            "can_spawn": [],
            "tools": ["write_file", "report"],
            "budget": {"tokens": 200000, "wall_seconds": 240},
        }
    },
}

ROOT_PROMPT = """你是最小 workflow 的 root worker。

目标：用最短路径完成用户任务，结束时必须调用 `report`，在 summary 里写清你做了什么、结果是什么。
任务要求实际文件时用 `write_file` 交付。
"""

FIXTURE = {
    "id": "hello-artifact",
    "input": {"task": "创建 result.txt，内容为 hello，末尾一个换行。保存后提交 report。", "seed": "seed"},
    "expected": {"checks": [{"name": "hello artifact", "script": "check.py"}]},
}

README = """# hello（forchat init 生成）

```powershell
python -m forchat --workflow workflow.json "你的目标"
```

先校验配置，再用样例验证：

```powershell
python -m forchat --check workflow.json
python -m forchat --validate-workflow .
```

第二条命令使用已配置的模型。先单测 root 模板，再用完整工作流运行同一个小案例。
验证报告含改前改后的独立检查。回修时加 `--baseline <上一次的 validation.json>`。
新增模板时，在 `validation.plan.json` 里给每个独立模板增加案例。
"""


def init_project(target: Path | str, *, workflow_id="hello", name="hello", preset="starter",
                 library: Path | None = None, draft=False, reuse_cases=None, requirement: str = "") -> list[Path]:
    folder = Path(target)
    if not isinstance(workflow_id, str) or not SAFE_ID.fullmatch(workflow_id):
        raise ValueError("invalid workflow id")
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 100:
        raise ValueError("workflow name must contain 1–100 characters")
    if preset not in ("starter", "delivery"):
        raise ValueError("unknown workflow preset")
    case = "cases/hello/fixture.json"
    workflow = deepcopy(WORKFLOW)
    workflow["name"] = name
    plan = {"workers": {"root": [case]}, "integration": [case]}
    role = ROOT_PROMPT
    bundled_cases = []
    if preset == "delivery":
        if library is None:
            raise ValueError("delivery preset requires the case library")
        reuse = {"delivery_integrator": ["delivery-integrator", "delivery-integrator-missing",
                                         "delivery-integrator-conflict"],
                 "reviewer": ["false-acceptance", "reviewer-versioned"],
                 "delivery_closer": ["delivery-closer", "delivery-closer-ready"]}
        root = workflow["workers"]["root"]
        root["tools"] = ["read", "spawn", "spawn_batch", "wait_workers", "read_worker_report", "report"]
        bundled_cases = ["delivery-team"]
        plan = {"workers": {},
                "integration": ["cases/delivery-team/fixture.json"]}
        role = (
            "你负责交付收口。读取运行目标与任务清单。先派 delivery_integrator 整合产物，"
            "同时派 reviewer 核对独立验收证据。等待两者交付，再派 delivery_closer 对账。"
            "将每个阶段的明确输入路径、输出路径和版本交给 worker。"
            "发现阻塞时以 FAIL 收尾，不能改写验收记录。最终调用 report。\n"
        )
    else:
        reuse = {}
    reuse.update(reuse_cases or {})
    if reuse:
        root = workflow["workers"]["root"]
        root["tools"] = list(dict.fromkeys([*root["tools"], "spawn", "wait_workers", "read_worker_report"]))
        root["can_spawn"] = list(reuse)
        workflow["workers"].update({template: {"use": template} for template in reuse})
        workflow["limits"].update(max_workers=len(reuse) + 1, max_concurrent=2)
        plan["workers"] = {template: [f"cases/{case_id}/fixture.json" for case_id in case_ids]
                           for template, case_ids in reuse.items()}
        bundled_cases = list(dict.fromkeys([*bundled_cases, *(key for keys in reuse.values() for key in keys)]))
        if library is None or any(not (library / key / "fixture.json").is_file() for key in bundled_cases):
            raise ValueError("the reusable cases are unavailable")
        role += "按目标选择相关 worker；等待所派 worker 的报告，核对产物和证据，再提交最终报告。\n"
    if not isinstance(requirement, str) or len(requirement) > 12000:
        raise ValueError("workflow requirement must be a string of up to 12000 characters")
    if requirement.strip():
        role += "\n工作流要求\n" + requirement.strip() + "\n"
    configs = {
        "workflow.json": workflow,
        "workflow.package.json": {
            "schema_version": "1", "id": workflow_id, "name": name.strip(), "version": "1.0.0",
            "entry": "workflow.json", "permissions": ["filesystem"],
            **({"draft": True} if draft else {}),
        },
        "validation.plan.json": plan,
        **({case: FIXTURE} if preset == "starter" else {}),
    }
    files = {name: json.dumps(config, ensure_ascii=False, indent=2) + "\n"
             for name, config in configs.items()}
    files.update({
        "prompts/root.md": role,
        "README.md": README.replace("先单测 root 模板，再用完整工作流运行同一个小案例。",
                                   "先测试独立模板，再运行整包验收。"),
    })
    if preset == "starter":
        files.update({
            "cases/hello/seed/input.txt": "Starter workflow fixture.\n",
            "cases/hello/check.py": (
                "from pathlib import Path\n\n"
                "output = Path('result.txt')\n"
                "assert output.is_file() and output.read_text(encoding='utf-8') == 'hello\\n'\n"
            ),
        })
    if bundled_cases and library is not None:
        files["cases/check_support.py"] = (library / "check_support.py").read_text(encoding="utf-8")
    targets = [folder / name for name in files]
    for path in targets:
        if path.exists():
            raise FileExistsError(f"{path} 已存在")
    for case_id in bundled_cases:
        if (folder / "cases" / case_id).exists():
            raise FileExistsError(f"case already exists: {case_id}")
    for path, content in zip(targets, files.values()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for case_id in bundled_cases:
        shutil.copytree(library / case_id, folder / "cases" / case_id,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return targets
