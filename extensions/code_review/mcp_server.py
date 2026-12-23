"""Code review MCP: deterministic diff/file review checks."""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from _common import ok, serve

from forchat import subproc
from forchat.check_specs import relative_check_path
from forchat.code_review_checks import review_notices
from forchat.secrets_runtime import redact_secrets
from forchat.text import TOOL_RESULT_CONTEXT_CHARS, clip_text
from forchat.workspace_scan import IGNORED_PARTS, protected_path_problem

TOOLS = [
    {"name": "review_diff", "description": "检查 Git 候选新增行。提供 candidate 时对比两次提交，省略时对比工作树。",
     "_meta": {"forchat/workspacePaths": {"cwd": "."}},
     "inputSchema": {"type": "object", "properties": {
         "cwd": {"type": "string"}, "base": {"type": "string", "description": "比较基准，默认 HEAD"},
         "candidate": {"type": "string", "description": "已提交候选的 Git 版本"},
         "include_diff": {"type": "boolean", "default": False,
                          "description": "附上限长的统一差异，标明是否完整、截断或有内容被隐藏"}}}},
    {"name": "review_file", "description": "检查单个文件的调试残留、TODO、危险模式",
     "_meta": {"forchat/workspacePaths": {"path": None}},
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string"}}, "required": ["path"]}},
]

def _issues(text: str, label: str) -> list[str]:
    return [f"{label}:{notice.line}: {notice.detail}" for notice in review_notices(text)]


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _git_path(name):
    name = name.rstrip("\t")
    if name.startswith('"'):
        # Git quotes the UTF-8 path bytes using C escapes.
        return ast.literal_eval("b" + name).decode("utf-8", errors="replace")
    return name


def _added_lines(lines):
    path = None
    new_line = None
    for line in lines:
        if line.startswith("diff --git "):
            path = new_line = None
        elif new_line is None and line.startswith("+++ "):
            path = _git_path(line[4:]).removeprefix("b/")
        elif match := _HUNK.match(line):
            new_line = int(match.group(1))
        elif path is not None and new_line is not None:
            if line.startswith("+"):
                yield path, new_line, line[1:]
                new_line += 1
            elif line.startswith(" "):
                new_line += 1


def _safe_patch_path(cwd, name, prefix):
    name = _git_path(name)
    if name == "/dev/null":
        return True
    relative = name.removeprefix(prefix).replace("\\", "/")
    if (not name.startswith(prefix) or not relative_check_path(relative)
            or any(ord(char) < 32 for char in relative)):
        return False
    path = Path(relative)
    parts = {part.casefold() for part in path.parts}
    if (protected_path_problem(path) or parts & IGNORED_PARTS
            or any(part.startswith(".env.") or part.endswith(".env") for part in parts)):
        return False
    resolved = (cwd / path).resolve()
    return resolved.is_relative_to(cwd) and not protected_path_problem(resolved)


def _visible_patch(cwd, section):
    header, hunk, _ = section.partition("\n@@ ")
    if not hunk:
        return False
    paths = [line[4:] for line in header.splitlines() if line.startswith(("--- ", "+++ "))]
    try:
        return len(paths) == 2 and all(_safe_patch_path(cwd, path, prefix)
                                       for path, prefix in zip(paths, ("a/", "b/"), strict=True))
    except (OSError, RuntimeError, SyntaxError, ValueError):
        return False


def _with_patch(summary, diff, cwd):
    summary = clip_text(summary, 2400, "审查摘要")
    limit = TOOL_RESULT_CONTEXT_CHARS - len(summary) - 160
    chunks = []
    size = omitted = redacted = 0
    truncated = False
    for section in re.split(r"(?m)(?=^diff --git )", diff):
        if not section:
            continue
        if not _visible_patch(cwd, section):
            omitted += 1
            continue
        for line in section.splitlines(keepends=True):
            if any(notice.rule == "possible-secret" for notice in review_notices(line)):
                marker = line[0] if line[0] in " +-" else ""
                safe = marker + "«redacted possible secret»" + ("\n" if line.endswith("\n") else "")
            else:
                safe = redact_secrets(line)
            redacted += safe != line
            if truncated or size + len(safe) > limit:
                truncated = True
                continue
            chunks.append(safe)
            size += len(safe)
    complete = not (truncated or omitted or redacted)
    status = (f"DIFF complete={str(complete).lower()} truncated={str(truncated).lower()} "
              f"omitted_sections={omitted} redacted_lines={redacted}")
    patch = "".join(chunks).rstrip("\n")
    return f"{summary}\n\n{status}" + (f"\n{patch}" if patch else "")


def review_diff(args: dict) -> str:
    include_diff = args.get("include_diff", False)
    if type(include_diff) is not bool:
        return "git diff failed: include_diff must be a boolean"
    cwd = Path(args.get("cwd") or ".").resolve()
    requested = {"base": args.get("base", "HEAD")}
    frozen = "candidate" in args
    if frozen:
        requested["candidate"] = args["candidate"]
    revisions = []
    for name, revision in requested.items():
        if not isinstance(revision, str) or not revision.strip() or revision.startswith("-"):
            return f"git diff failed: {name} must be a revision"
        if frozen:
            commit = subproc.run(["git", "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"],
                                 cwd=cwd, timeout=60)
            if commit.returncode:
                return f"git diff failed: cannot resolve {name} to a commit"
            revision = commit.stdout.strip()
        revisions.append(revision)
    compared = f" base={revisions[0]} candidate={revisions[1]}" if frozen else ""
    options = ["--submodule=short"] if include_diff else []
    proc = subproc.run(["git", "-c", "core.quotePath=true", "diff", "--no-color", "--no-ext-diff",
                        "--no-textconv", "--relative", "--src-prefix=a/", "--dst-prefix=b/", *options, *revisions, "--", "."],
                       cwd=cwd, timeout=60)
    if proc.returncode != 0:
        return "git diff failed: " + (proc.stderr or "").strip()[:500]
    diff = proc.stdout
    if not diff:
        summary = "NO_CHANGES\nNo tracked changes against the selected base. Check the candidate and base." + compared
        return _with_patch(summary, diff, cwd) if include_diff else summary
    lines = diff.rstrip("\n").split("\n")
    issues = []
    additions = 0
    for path, number, content in _added_lines(lines):
        additions += 1
        issues.extend(f"{path}:{number}: {notice.detail}" for notice in review_notices(content))
    stats = f"diff lines={len(lines)} chars={len(diff)} added lines checked={additions}{compared}"
    if len(lines) > 2000:
        issues.append("diff: too large (>2000 lines); split the change")
    if not issues:
        verdict = "PASS" if additions else "NO_ADDED_LINES"
        summary = f"{verdict}\n{stats}"
    else:
        summary = f"REVIEW\n{stats}\n" + "\n".join(f"- {item}" for item in issues[:80])
    return _with_patch(summary, diff, cwd) if include_diff else summary


def review_file(args: dict) -> str:
    path = Path(args.get("path") or "").resolve()
    if not path.is_file():
        return f"file not found: {path}"
    text = path.read_text(encoding="utf-8", errors="replace")
    issues = _issues(text, path.name)
    if not issues:
        return f"PASS\n{path.name} lines={len(text.splitlines())}"
    return f"REVIEW\n{path.name} lines={len(text.splitlines())}\n" + "\n".join(
        f"- {item}" for item in issues[:80])


def handle(name: str, args: dict) -> dict:
    if name == "review_diff":
        return ok(review_diff(args))
    if name == "review_file":
        return ok(review_file(args))
    return ok(f"unknown tool: {name}", True)


if __name__ == "__main__":
    raise SystemExit(serve("code-review", "0.1.0", TOOLS, handle))
