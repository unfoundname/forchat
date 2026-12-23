"""Stage a node-scoped workflow revision as a separate catalog draft."""
from __future__ import annotations

import difflib
import json
import os
import shutil
import stat
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from .primitives.authoring import WorkflowChangeSet
from .run_definition import load_definition
from .skills import available_skills, parse_skill
from .template_inventory import workflow_worker_detail
from .workflow_package import PACKAGE_FILENAME, SAFE_ID, load_from_dir
from .workflow_package_files import protected_workflow_file_part, workflow_file_stat
from .workflow_package_files import workflow_package_file
from .atomic_file import read_regular_file
from .secrets_runtime import redact_secrets

_PROTECTED_FIELDS = {"use", "specialize", "role_file", "scope", "command_scope", "check_scope", "check_scope_source"}
_MAX_PACKAGE_BYTES = 32 * 1024 * 1024
_MAX_PACKAGE_ENTRIES = 1000
_MISSING = object()


class WorkflowRevisionConflict(ValueError):
    """The inspected definition no longer matches the revision request."""


def _copy_package(source: Path, destination: Path) -> None:
    count = size = 0
    for parent, dirs, files in os.walk(source, followlinks=False):
        original = Path(parent)
        target = destination / original.relative_to(source)
        target.mkdir(parents=True, exist_ok=True)
        dirs[:] = [name for name in dirs if not protected_workflow_file_part(name)]
        for name in dirs + [name for name in files if not protected_workflow_file_part(name)]:
            count += 1
            if count > _MAX_PACKAGE_ENTRIES:
                raise ValueError("工作流包文件过多")
            path = original / name
            info = workflow_file_stat(path)
            if name in dirs:
                if not stat.S_ISDIR(info.st_mode):
                    raise ValueError("工作流包包含非普通目录")
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("工作流包包含非普通文件")
            if info.st_nlink > 1:
                raise ValueError("工作流草稿不能复制硬链接")
            size += info.st_size
            if size > _MAX_PACKAGE_BYTES:
                raise ValueError("工作流包过大")
            shutil.copyfile(path, target / name)


def _text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _diff(before: str, after: str, old_name: str, new_name: str) -> str:
    return "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                         fromfile=old_name, tofile=new_name, lineterm=""))


def revise_workflow_node(registry, item: dict, name: str, payload: dict, *,
                         draft_id: str | None = None, draft_name: str | None = None,
                         skill_manifest: str | None = None, skill_name: str | None = None) -> dict:
    """Validate a scoped candidate, reusing catalog installation for the draft."""
    if set(payload) - {"baseDigest", "raw", "roleText"}:
        raise ValueError("未知的节点草稿字段")
    base_digest, patch = payload.get("baseDigest"), payload.get("raw")
    role = payload.get("roleText")
    if not isinstance(base_digest, str) or not isinstance(patch, dict):
        raise ValueError("请提供当前定义摘要和节点配置")
    if "roleText" in payload and (not isinstance(role, str) or not role.strip()):
        raise ValueError("节点指令不能为空")
    if role is not None:
        role.encode("utf-8")

    source = Path(item["path"])
    workflow_file_stat(source)
    source = source.resolve()
    if source.parent not in (registry.builtin_root.resolve(), registry.installed_root.resolve()):
        raise ValueError("工作流包超出目录范围")
    before = workflow_worker_detail(item, name)
    if before["baseDigest"] != base_digest:
        raise WorkflowRevisionConflict("工作流已更新，请重新打开节点后编辑")
    original = before["raw"]
    adding_skill = skill_manifest is not None or skill_name is not None
    if adding_skill and (patch != original or role is not None):
        raise ValueError("挂载技能时仅更改这个节点的 skills。")
    if skill_manifest is not None and skill_name is not None:
        raise ValueError("一次选择一个技能来源。")
    for field in _PROTECTED_FIELDS:
        if patch.get(field, _MISSING) != original.get(field, _MISSING):
            raise ValueError(f"节点草稿不能直接更改 {field}")
    original_role = before["effective"].get("role", "")
    if not adding_skill and patch == original and role in (None, original_role):
        raise ValueError("节点没有修改")

    if draft_id is None:
        draft_id = f"{item['id'][:55]}-draft-{uuid.uuid4().hex[:12]}"
    if not isinstance(draft_id, str) or not SAFE_ID.fullmatch(draft_id):
        raise ValueError("invalid workflow id")
    if registry.get(draft_id):
        raise FileExistsError(f"workflow already exists: {draft_id}")
    if draft_name is None:
        draft_name = f"{item['name']} · 草稿"
    if not isinstance(draft_name, str) or not 0 < len(draft_name.strip()) <= 100:
        raise ValueError("workflow name must contain 1–100 characters")
    with TemporaryDirectory(prefix="forchat-workflow-draft-") as directory:
        candidate = Path(directory) / "package"
        _copy_package(source, candidate)
        copied = workflow_worker_detail({**item, "path": str(candidate)}, name)
        if copied["baseDigest"] != base_digest:
            raise WorkflowRevisionConflict("生成草稿时工作流已更新，请重试")

        target = candidate / "workflow.json"
        definition = json.loads(target.read_bytes())
        version = int(definition.get("version", 1)) + 1
        definition.update(name=draft_name, version=version)
        candidate_node = dict(patch)
        skill_change = _mount_skill(candidate, name, candidate_node, skill_manifest, skill_name) if adding_skill else None
        if role is not None and role != original_role:
            prompt = Path("prompts") / f"{draft_id}.md"
            (candidate / prompt).parent.mkdir(parents=True, exist_ok=True)
            (candidate / prompt).write_text(role, encoding="utf-8", newline="\n")
            candidate_node.pop("role", None)
            candidate_node["role_file"] = prompt.as_posix()
        else:
            prompt = None
        definition["workers"][name] = candidate_node
        target.write_text(_text(definition), encoding="utf-8", newline="\n")
        load_definition(target)

        metadata = load_from_dir(candidate) or {"schema_version": "1"}
        metadata.update(id=draft_id, name=draft_name, version=str(version), draft=True, entry="workflow.json")
        (candidate / PACKAGE_FILENAME).write_text(_text(metadata), encoding="utf-8", newline="\n")
        label = f"workflow.json / {name}"
        changes = _diff(_text(original), _text(candidate_node), label, label)
        files = ["workflow.json", PACKAGE_FILENAME]
        if skill_change:
            skill_path, skill_diff = skill_change
            files.append(skill_path)
            changes += "\n" + skill_diff
        if prompt is not None:
            changes += "\n" + _diff(original_role, role, before.get("roleFile") or f"{name} 的原指令", prompt.as_posix())
            files.append(prompt.as_posix())
        revision = WorkflowChangeSet(
            workflow_id=item["id"], base_version=str(version - 1), new_version=str(version),
            kind="patch", changed_files=tuple(files), diff=changes, checks=("workflow-definition",),
        )
        current = workflow_worker_detail({**item, "path": str(candidate)}, name)
        history = dict(revision.to_dict(), node=name, baseDigest=base_digest,
                       digest=current["baseDigest"], revisionId=draft_id)
        (candidate / "workflow-change.json").write_text(_text(history), encoding="utf-8", newline="\n")
        saved = registry.install(candidate)
    return {"id": saved["id"], "name": saved["name"], "baseId": item["id"], "version": version,
            "validation": "configuration-passed", "diff": changes}


def revision_history(registry, current):
    """Traverse explicit change records. Do not infer a parent from its name or version."""
    rows, seen = [], set()
    warning = ""
    while current:
        identifier = current["id"]
        if identifier in seen or len(seen) >= 100:
            warning = "版本关系存在循环或过长，已停止展开"
            break
        seen.add(identifier)
        row = {"id": identifier, "name": current["name"], "version": current.get("version"),
               "enabled": bool(current.get("enabled")), "draft": bool(current.get("draft"))}
        rows.append(row)
        root = Path(current["path"])
        try:
            path = workflow_package_file(root, Path("workflow-change.json"))
            data = read_regular_file(path, 1_048_576)
            change = json.loads(data or b"null")
            if not isinstance(change, dict) or change.get("revisionId", identifier) != identifier:
                raise ValueError("invalid revision record")
            parent = change["workflow_id"]
            if not isinstance(parent, str) or not SAFE_ID.fullmatch(parent):
                raise ValueError("invalid parent")
            row.update(baseId=parent, baseVersion=change["base_version"], version=change["new_version"],
                       diff=redact_secrets(str(change["diff"])), evaluation=change.get("validation","pending"),
                       createdAt=change.get("created_at"))
            if node := change.get("node"):
                row.update(node=node, baseDigest=change.get("baseDigest"))
                actual = workflow_worker_detail(current, node)["baseDigest"]
                if actual != change.get("digest"):
                    warning = "已安装定义在保存后发生变化，差异仅代表当时的记录"
                else:
                    row["validation"] = "configuration-passed"
            current = registry.get(parent)
            if not current:
                warning = "来源定义已不在工作流目录中"
        except FileNotFoundError:
            break
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            warning = "部分历史记录无法核对"
            break
    return {"revisions":rows,"warning":warning}


def _mount_skill(package: Path, node_name: str, raw: dict, manifest: str | None, selected: str | None):
    catalog = available_skills(package)
    if selected is not None:
        if not isinstance(selected, str) or selected not in catalog:
            raise ValueError("所选技能在当前目录中不可用。")
        manifest = catalog[selected].path.read_text(encoding="utf-8")
    if not isinstance(manifest, str) or not manifest.strip():
        raise ValueError("请提供 SKILL.md 文本。")
    proposed = parse_skill(manifest, Path(selected or "attachment") / "SKILL.md", require_name=selected is None)
    name = proposed.name
    if not SAFE_ID.fullmatch(name) or name.endswith(".") or Path(name).is_reserved():
        raise ValueError("技能名称不能作为包内目录名。")
    definition = load_definition(package / "workflow.json")
    mounted = definition.workers[node_name].skills
    prior = catalog.get(name)
    destination = Path("skills") / name / "SKILL.md"
    if prior and prior.path.is_relative_to(package / "skills"):
        destination = prior.path.relative_to(package)
    old_text = prior.path.read_text(encoding="utf-8") if prior else ""
    if prior and old_text != manifest:
        if any(name in worker.skills for key, worker in definition.workers.items() if key != node_name):
            raise ValueError("其他节点仍使用同名技能。请为新内容使用独立名称。")
    if name not in mounted:
        raw["skills"] = [*raw.get("skills", []), name]
    elif (package / destination).is_file() and manifest == old_text:
        raise ValueError("节点已挂载这个版本的技能。")
    (package / destination).parent.mkdir(parents=True, exist_ok=True)
    (package / destination).write_text(manifest, encoding="utf-8", newline="\n")
    return destination.as_posix(), _diff(old_text, manifest, name, destination.as_posix())
