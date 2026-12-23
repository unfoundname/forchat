"""Keep volatile measurements in release records. Do not rewrite user files."""

import re
from pathlib import Path

from ...worktree import git_at
from ..candidate_verification import verification_leaf
from ..workflow_gates import development_checks, manages_project_commands
from .project_delivery import routine_only

README_RULE = (
    "README 只引用发布记录和测试记录的相对路径，保留稳定的使用说明、核验命令、结果与局限。"
    "本次产物的大小、SHA-256、构建提交、测试读数和耗时只放在记录文件，不复制到 README。"
)

_DIGEST = re.compile(r"(?<![\da-f])[\da-f]{64}(?![\da-f])", re.I)
_DOCUMENT = re.compile(r"\breadme(?:\.[a-z-]+)?(?:\.md|\.markdown)?\b", re.I | re.ASCII)
_RELEASE = re.compile(
    r"\.(?:zip|exe|msi|dmg|asar|apk|aab|tar|tgz|deb|rpm)\b|发布包|安装包|打包|发布产物|构建产物|"
    r"\b(?:release|installer|bundle|archive|payload)\b",
    re.I | re.ASCII,
)


def release_sync_only(text):
    """Conservative shortcut for unambiguous requests to transcribe a package snapshot."""
    if not (_DOCUMENT.search(text) and _RELEASE.search(text)):
        return False
    if not re.search(
        r"(?:只|仅)(?:需|再)?(?:修)?改\s*[\x60*]*\s*README|(?:only|just)\s+(?:update|edit)\s+README",
        text,
        re.I,
    ):
        return False
    # A numbered brief or an additional assignment can include real fixes.
    if re.search(r"(?m)^\s*\d+[)）.、]\s*|另外|除此之外|另请|同时(?:还|需要|补充|修)", text):
        return False
    if re.search(
        r"(?:安装步骤|启动方式|使用说明|新增|补充.{0,10}(?:功能|测试|说明|用法)|修复|修正|删除|移除|去掉|去易变|"
        r"改为引用|已知局限|同步更新.{0,10}(?:章节|脚本)|\b(?:remove|replace with a link|fix|usage)\b)",
        text,
        re.I,
    ):
        return False
    return bool(
        _DIGEST.search(text)
        and re.search(r"同步|更新|写入|填入|替换|回填|\b(?:update|copy|record)\b", text, re.I)
    )


def redundant_assignment(runtime, sender, template, text, *, target=None):
    if not development_checks(runtime.wf, template) or verification_leaf(sender):
        return ""
    if target and (target.parent_id != sender.id or target.report is None or verification_leaf(target)):
        return ""
    if release_sync_only(text):
        return "不用为抄录发布数字派工。" + README_RULE
    if manages_project_commands(runtime.wf) and routine_only(text):
        return ("项目初始化、安装、构建、打包、验包和最终报告由主控直接处理。"
                "请保留产品需求和必要的实现修复，命令由主控用 bash 执行。")
    return ""


_MEASURE = re.compile(
    r"(?P<quantity>\b\d[\d,]*(?:\.\d+)?\s*(?:bytes?|[kmgt]i?b|字节|ms|毫秒)(?![a-z]))"
    r"|(?:sha[- ]?256|digest|哈希)\W{0,8}[a-f\d]{7,64}"
    r"|(?:构建提交|关联提交|构建版本|build commit|git\.commit)\W{0,12}[a-f\d]{7,40}",
    re.I | re.ASCII,
)
_THRESHOLD = re.compile(
    r"(?:大于|小于|至少|至多|高于|低于|超过|不满|不少于|不多于|最[大小]值(?:为)?|[<>]=?|[≤≥]"
    r"|\b(?:at least|at most|greater than|less than|no more than))\s*$",
    re.I | re.ASCII,
)
_OBSERVED = re.compile(r"本次|本轮|实测|实际(?:大小|体积|耗时)|\b(?:measured|actual|observed|this build)\b", re.I)
_MEASUREMENT_CONTEXT = re.compile(
    r"产物|载荷|构建提交|关联提交|打包耗时|构建耗时|实测|测试耗时|自测结果|"
    r"build commit|git\.commit|package:|sha[- ]?256|\.zip|\.exe|\.asar",
    re.I,
)
_README_NAMES = ("readme", "readme.md", "readme.markdown")
_README_FILES = tuple(":(top,icase,literal)" + n for n in _README_NAMES)


def readme_file(path):
    target = Path(path)
    return len(target.parts) == 1 and target.name.casefold() in _README_NAMES


def _measured_line(body):
    if _DIGEST.search(body) and (_RELEASE.search(body) or _MEASUREMENT_CONTEXT.search(body)):
        return True
    for sentence in re.split(r"[。；;\n]|\.\s+", body):
        if not (_RELEASE.search(sentence) or _MEASUREMENT_CONTEXT.search(sentence)):
            continue
        for hit in _MEASURE.finditer(sentence):
            before = sentence[: hit.start()]
            if (hit.group("quantity") and _THRESHOLD.search(before)
                    and not _OBSERVED.search(before)):
                # A limit authorizes no measurements later in the same sentence.
                continue
            if re.search(r"第\s*$", before):
                continue
            if re.search(
                r"free space|可用空间|磁盘空间|最低要求|最少需要", sentence, re.I
            ) and not _DIGEST.search(sentence):
                continue
            return True
    return False


def readme_change_problem(tree, base, head):
    """Compare committed text regardless of which edit tool or shell produced it."""
    if base == head:
        return ""
    diff = git_at(
        tree,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "--unified=0",
        base,
        head,
        "--",
        *_README_FILES,
        timeout=12,
    )
    if diff.returncode or "\ufffd" in diff.stdout or re.search(r"(?m)^Binary files ", diff.stdout):
        return "无法核对 README 的变更，请保留可读的 UTF-8 文档。"
    line = 0
    issues = []
    for row in diff.stdout.splitlines():
        if row.startswith("diff --git "):
            line = 0
        if match := re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", row):
            line = int(match[1])
        elif line and row.startswith("+"):
            body = row[1:].replace("\x60", "")
            if _measured_line(body):
                issues.append(str(line))
            line += 1
    if issues:
        return f"README 第 {'、'.join(issues[:16])} 行新增了随构建变化的实测值。{README_RULE}更正后提交并复验文档。"
    return ""
