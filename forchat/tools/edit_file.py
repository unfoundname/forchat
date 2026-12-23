"""edit_file：精确替换，不重写整个文件（省 token、少误伤）。

整段持有按路径的写锁（跨进程排队），替换后原子写回；
可选 `expected_sha256` / `expected_mtime` 做乐观并发校验。
"""
from __future__ import annotations

from ..registry import tool
from ..tool_output import ToolOutput
from ._files import VersionConflict, check_expected, file_target, write_text
from ._locks import LockTimeout, path_lock


def _replace(text, path, old_string, new_string, replace_all):
    count = text.count(old_string)
    if count == 0:
        raise ValueError(f"错误：在 {path} 里没找到 old_string。请用 grep 定位目标，再用 read(format='json') "
                "读取该段当前原文，按返回的 text 保留缩进和换行后重试。")
    if count > 1 and not replace_all:
        lines = []
        start = 0
        for _ in range(min(count, 4)):
            index = text.index(old_string, start)
            lines.append(str(1 + text.count("\n", 0, index)))
            start = index + len(old_string)
        raise ValueError(
            f"错误：old_string 在 {path} 里出现了 {count} 次，"
            f"匹配起始行包括 {', '.join(lines)}。读取目标附近的原文并补足唯一上下文；"
            "仅在确实要替换所有匹配时使用 replace_all=true。"
        )

    updated = text.replace(old_string, new_string) if replace_all else text.replace(
        old_string, new_string, 1
    )
    return updated, count if replace_all else 1


@tool(
    description="对已有文件做精确文本替换：old_string 必须在文件里出现且默认要求唯一。"
                "改一两行用它，不要用 write_file 整文件重写。",
    params={
        "path": "目标文件路径",
        "edits": {
            "description": "同一文件多处改动按顺序填写。单项参数作为首项，重复首项只处理一次。失败全部不写。",
            "minItems": 1,
            "items": {"type": "object", "required": ["old_string", "new_string"], "additionalProperties": False,
                      "properties": {"old_string": {"type": "string", "minLength": 1},
                                     "new_string": {"type": "string"}, "replace_all": {"type": "boolean"}}},
        },
        "old_string": "要被替换的原文（带足够上下文，保证唯一）",
        "new_string": "替换后的文本（空字符串表示删除）",
        "replace_all": "为 true 时替换所有匹配，默认 false（要求唯一）",
        "expected_sha256": "可选：改前要求文件 sha256 等于它（空 = 不校验）",
        "expected_mtime": "可选：改前要求文件 mtime 等于它（0 = 不校验）",
    },
)
def edit_file(
    path: str,
    old_string: str | None = None,
    new_string: str | None = None,
    replace_all: bool = False,
    expected_sha256: str = "",
    expected_mtime: float = 0.0,
    edits: list[dict] | None = None,
) -> str:
    target = file_target(path)
    if not target.is_file():
        return f"错误：文件不存在 -> {path}"
    if edits is not None and (not isinstance(edits, list) or not edits):
        return "错误：edits 需要非空替换数组"
    operations = list(edits or ())
    if edits is None or old_string is not None or new_string is not None or replace_all:
        single = {"old_string": old_string, "new_string": new_string, "replace_all": replace_all}
        first = operations[0] if operations else None
        if not isinstance(first, dict) or {"replace_all": False, **first} != single:
            operations.insert(0, single)
    for index, op in enumerate(operations):
        if (not isinstance(op, dict) or set(op) - {"old_string", "new_string", "replace_all"}
                or not isinstance(op.get("old_string"), str) or not op["old_string"]
                or not isinstance(op.get("new_string"), str) or type(op.get("replace_all", False)) is not bool):
            where = f"edits[{index}]" if edits is not None else "本次替换"
            return (f"错误：{where} 格式无效。每项只填非空 old_string、字符串 new_string 和可选布尔值 replace_all。"
                    "文件没有修改，请修正后重发整组。")

    try:
        with path_lock(target):
            problem = check_expected(target, expected_sha256, expected_mtime)
            if problem:
                return problem

            text = target.read_text(encoding="utf-8", errors="replace")
            new_text = text
            count = 0
            for index, op in enumerate(operations, 1):
                try:
                    new_text, matches = _replace(new_text, path, op["old_string"], op["new_string"], op.get("replace_all", False))
                except ValueError as exc:
                    return str(exc) + (f"（第 {index} 项，整批未写入）" if edits is not None else "")
                count += matches
            try:
                backup, digest = write_text(target, new_text, expected_sha256, expected_mtime)
            except VersionConflict as exc:
                return str(exc)
            except OSError as exc:
                return f"错误：写入失败 {path}: {exc}"
    except LockTimeout as exc:
        return f"错误：文件正被其他 worker 写入，请稍后重试（{exc}）"

    note = f"（旧内容已备份到 {backup}）" if backup else ""
    delta=len(new_text)-len(text)
    return ToolOutput(f"已编辑 {path}（替换 {count} 处，{delta:+d} 字符，sha256={digest}）{note}",
                      {"path":path, "replacements":count, "delta":delta, "sha256":digest})
