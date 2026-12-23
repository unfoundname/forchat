"""Persist conversation worker drafts as ordinary worker template files."""
from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from .primitives.worker_catalog import load_worker_catalog
from .tool_bridge import known_names
from .workflows.definition import WorkflowDef

_TEXT_FIELDS = {
    "name": ("名称", 80),
    "description": ("职责", 500),
    "inputs": ("输入", 2000),
    "outputs": ("产物", 2000),
    "acceptance": ("验收条件", 2000),
    "role": ("提示词", 10000),
}
DEFAULT_BUDGET = {"tokens": 40_000, "wall_seconds": 600}
MAX_FORM_BODY = 128 * 1024
FORM_ID = re.compile(r"wf-[a-f0-9]{16}")
_SESSION_ID = re.compile(r"s-[a-f0-9]{12}")


class WorkerFormAlreadySaved(ValueError):
    """The same form was already saved with different values."""


def worker_form_values(data: object) -> dict:
    if not isinstance(data, dict) or set(data) != {*_TEXT_FIELDS, "tools", "budget"}:
        raise ValueError("Worker 表单字段不完整或含未知字段。")
    values = {}
    for field, (label, limit) in _TEXT_FIELDS.items():
        value = data[field]
        if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
            raise ValueError(f"{label}需要 1–{limit} 个字符。")
        value = value.strip()
        value.encode("utf-8")
        values[field] = value
    tools = data["tools"]
    if not isinstance(tools, list) or any(
        not isinstance(name, str) or not name.strip() for name in tools
    ):
        raise ValueError("工具应为最多 30 个工具名。")
    tools = list(dict.fromkeys([*(name.strip() for name in tools), "report"]))
    if len(tools) > 30:
        raise ValueError("最多可选 30 个工具（含 report）。")
    budget = data["budget"]
    if not isinstance(budget, dict) or set(budget) != {"tokens", "wall_seconds"} or any(
        type(budget[key]) is not int or not 1 <= budget[key] <= maximum
        for key, maximum in (("tokens", 100_000_000), ("wall_seconds", 86_400))
    ):
        raise ValueError("预算须包含正整数 token 数（最多 100,000,000）和时限秒数（最多 86,400）。")
    return {**values, "tools": tools, "budget": budget}


def _folder(root: Path, session_id: str, form_id: str) -> Path:
    if not _SESSION_ID.fullmatch(session_id) or not FORM_ID.fullmatch(form_id):
        raise ValueError("表单标识无效。")
    return root / "worker-drafts" / session_id / form_id


def saved_worker_form(root: Path, session_id: str, form_id: str) -> dict | None:
    try:
        return json.loads((_folder(root, session_id, form_id) / "form.json").read_bytes())
    except FileNotFoundError:
        return None


def _existing(saved: dict, values: dict) -> dict:
    if saved["values"] != values:
        raise WorkerFormAlreadySaved("这张 Worker 表单已经保存。")
    return saved


def save_worker_form(root: Path, session_id: str, form_id: str, data: object) -> dict:
    values = worker_form_values(data)
    target = _folder(root, session_id, form_id)
    if saved := saved_worker_form(root, session_id, form_id):
        return _existing(saved, values)

    manifest = {
        "description": values["description"],
        "role_file": "role.md",
        "can_spawn": [],
        "tools": values["tools"],
        "budget": values["budget"],
    }
    role = "\n\n".join((
        f"# {values['name']}", values["role"],
        *(f"## {_TEXT_FIELDS[field][0]}\n{values[field]}" for field in ("inputs", "outputs", "acceptance")),
        "完成时调用 report，给出结论、证据和已交付的文件。",
    )) + "\n"
    files = [target.relative_to(root).joinpath(name).as_posix() for name in ("worker.json", "role.md")]
    form = {"id": form_id, "values": values, "saved": {"validation": "configuration-passed", "files": files}}
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".worker-draft-", dir=target.parent) as temp:
        staged = Path(temp) / form_id
        staged.mkdir()
        (staged / "worker.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8", newline="\n")
        (staged / "role.md").write_text(role, encoding="utf-8", newline="\n")
        catalog = load_worker_catalog(staged.parent)
        WorkflowDef.from_dict(
            {"name": values["name"], "entry": form_id, "workers": {form_id: {"use": form_id}}},
            staged, known_tools=known_names(), worker_catalog=catalog,
        )
        (staged / "form.json").write_text(json.dumps(form, ensure_ascii=False), encoding="utf-8")
        try:
            staged.rename(target)
        except OSError:
            if saved := saved_worker_form(root, session_id, form_id):
                return _existing(saved, values)
            raise
    return form
