"""Load instructions for the workers that explicitly mount a named skill."""
from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..workflow_package import SAFE_ID
from ..workflow_package_files import workflow_file_stat, workflow_package_file

_FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)(.*)\Z", re.S)
_TOOL_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*\Z")


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path
    required_tools: tuple[str, ...] = ()


def skills_dir() -> Path:
    return Path(os.environ.get("FORCHAT_SKILLS", Path.cwd() / "skills"))


def _required_tools(value: str) -> tuple[str, ...]:
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1].strip()
        if not value:
            return ()
    words = [word.strip("\"'") for word in re.split(r"[,\s]+", value)]
    if any(not _TOOL_NAME.fullmatch(word) for word in words):
        raise ValueError("required-tools 需要工具名称列表。")
    return tuple(dict.fromkeys(words))


def parse_skill(text: str, path: Path, *, require_name: bool = False) -> Skill:
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    match = _FRONTMATTER.match(text)
    body, meta = text.strip(), {}
    if match:
        body = match[2].strip()
        lines = match[1].splitlines()
        for i, line in enumerate(lines):
            if line[:1].isspace() or ":" not in line:
                continue
            key, value = (part.strip() for part in line.split(":", 1))
            if key not in {"name", "description", "required-tools"}:
                continue
            if key in meta:
                raise ValueError(f"SKILL.md 字段重复：{key}")
            if key == "required-tools" and not value:
                items = []
                for item in lines[i + 1:]:
                    if not item.strip().startswith("- "):
                        break
                    items.append(item.strip()[2:].strip())
                value = ",".join(items)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            meta[key] = value
    name = meta.get("name", path.parent.name)
    if require_name and ("name" not in meta or not SAFE_ID.fullmatch(name) or not body
                         or name.endswith(".") or Path(name).is_reserved()):
        raise ValueError("提供的 SKILL.md 须包含有效的 name 和技能正文。")
    tools = _required_tools(meta["required-tools"]) if "required-tools" in meta else ()
    return Skill(name, meta.get("description", ""), body, path, tools)


def _read_skills(root: Path, package: Path | None = None) -> dict[str, Skill]:
    found: dict[str, Skill] = {}
    if not root.is_dir():
        return found
    if package is not None:
        workflow_file_stat(root)
    for child in sorted(root.iterdir()):
        manifest = child / "SKILL.md"
        if not (child.is_dir() and manifest.is_file()):
            continue
        if package is not None:
            manifest = workflow_package_file(package, manifest.relative_to(package))
        skill = parse_skill(manifest.read_text(encoding="utf-8", errors="strict" if package else "replace"), manifest)
        if package is not None and skill.name in found:
            raise ValueError(f"工作流包内有同名技能：{skill.name}")
        found[skill.name] = skill
    return found


def load_skills() -> dict[str, Skill]:
    return _read_skills(skills_dir())


def available_skills(package: Path | None = None) -> dict[str, Skill]:
    skills = load_skills()
    if package is not None:
        skills.update(_read_skills(package / "skills", package))
    return skills


def package_skill_loader(package: Path, fallback: Callable[[str], str | None] | None) -> Callable[[str], str | None]:
    local = _read_skills(package / "skills", package)

    def load(name: str) -> str | None:
        if name in local:
            return local[name].body
        return fallback(name) if fallback is not None else None

    return load


def copy_package_skills(source: Path, destination: Path, names: set[str]) -> None:
    """Carry referenced package instructions when materializing a portable workflow."""
    if not names:
        return
    for name, skill in _read_skills(source / "skills", source).items():
        if name in names:
            target = destination / skill.path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(skill.path, target)
