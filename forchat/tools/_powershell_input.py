"""Unambiguous input forms for the local Windows terminal."""
from __future__ import annotations

import os
import re
from pathlib import Path

from ..isolation import visual_worktree, workspace
from ..primitives.git_args import git_query

_PYTHON = r"python(?:3)?(?:\.exe)?"
_HEREDOC = re.compile(
    rf"""(?P<python>{_PYTHON})[ \t]+-[ \t]+<<[ \t]*(?P<quote>['"]?)(?P<end>\w+)(?P=quote)[ \t]*\r?\n"""
    r"(?P<code>.*?)\r?\n(?P=end)[ \t\r\n]*", re.S | re.I)
_QUOTED = re.compile(
    rf'(?:^|[;|])[ \t]*(?:{_PYTHON}[ \t]+-c|Select-String\b[^;|\n]*?-Pattern)[ \t]+'
    r'"(?P<arg>(?:[^"\\`]|\\[^\n]|`[^\n])*)"(?=\s|$|[;|])', re.M | re.I)


_RECURSIVE_SEARCH = re.compile(
    r"^([ \t]*)Select-String[ \t]+-Path[ \t]+([\w./\\-]+)[ \t]+"
    r"-Include[ \t]+([\w*.?,/-]+)[ \t]+-Recurse(?=[ \t]+-Pattern[ \t])", re.I)
_LIST = re.compile(r"(?im)(^|;)([ \t]*)ls[ \t]+(?P<args>[\w./\\-]+(?:[ \t]+[\w./\\-]+)*)"
                   r"(?=[ \t]*(?:2>(?:&1|\$null)[ \t]*)?(?:[;|]|$))")


def _list_command(match):
    values = match["args"].split()
    flag = values.pop(0) if values and values[0] in ("-la", "-al", "-l", "-a", "-lA") else ""
    if any(value.startswith("-") for value in values) or not flag and len(values) < 2:
        return match[0]
    command = match[1] + match[2] + "Get-ChildItem"
    if flag and flag != "-l":
        command += " -Force"
    if values:
        command += " -LiteralPath " + ",".join("'" + value + "'" for value in values)
    return command


def _read_only_syntax(script: str) -> str:
    # Recognize only a leading Select-String invocation or simple literal
    # inspection statements. Never rewrite a quoted argument or script body.
    if _RECURSIVE_SEARCH.match(script):
        return _RECURSIVE_SEARCH.sub(r"\1Get-ChildItem -Path \2 -Include \3 -File -Recurse | Select-String", script)
    if not re.fullmatch(r"(?:[\w./\\ \t;|,>&-]|\$null\b)+", script, re.I):
        return script
    script = re.sub(r"(?<!\S)2>[ \t]*/dev/null(?=[ \t;|]|$)", "2>$null", script)
    script = _LIST.sub(_list_command, script)
    return re.sub(r"(?i)\|\s*(head|tail)\s+-(?:n\s+)?(\d+)(?=\s*(?:[;|]|$))",
                  lambda m: "| Select-Object -" + ("First" if m[1].lower() == "head" else "Last") + " " + m[2],
                  script)


def _snippet(script: str, legacy: bool) -> str:
    # CMD's /d changes drives, which PowerShell already does. Preserve the
    # literal argument and every following statement.
    script = re.sub(r"""(?i)^([ \t]*cd[ \t]+)/d[ \t]+(?=["']?[a-z]:[\\/])""", r"\1", script)
    # Recognise a single literal stdin document, never execute a second shell.
    if match := _HEREDOC.fullmatch(script.strip()):
        body = match["code"]
        if not re.search(r"(?m)^\s*['‘’]@|^" + re.escape(match["end"]) + r"\r?$", body):
            return "@'\n" + body + "\n'@ | " + match["python"] + " -"
    if '<<' in script or '--%' in script:
        return script
    script = _read_only_syntax(script)
    if '@""@' in script:
        script = re.sub(r'(?im)^@""@(?=[ \t]*\|[ \t]*Set-Content\b)', '""', script)
    if r'\"' not in script or "@'" in script or '@"' in script:
        return script

    def unescape(match):
        # Only a complete double-quoted argument can use C-style quote escapes.
        start = match.start("arg") - match.start()
        prefix = match[0][:start]
        native = legacy and re.search(rf'(?i){_PYTHON}\s+-c\s+"$', prefix)
        return prefix + match["arg"].replace(r'\"', r'\`"' if native else '`"') + '"'

    return _QUOTED.sub(unescape, script)


def _inspection(parts, prefix):
    if (len(parts) > 3 and parts[0].lower() in {"git", "git.exe"} and parts[1] == "-C"
            and Path(parts[2]) == prefix and git_query(parts[3:])):
        return [*parts[:2], ".", *parts[3:]]
    if parts and parts[0].lower() == "get-childitem":
        return ["." if Path(token) == prefix else token for token in parts]
    return parts


def local_input(command, work: Path, *, legacy: bool):
    """A project-relative checkout name can be repeated by a read-only query inside that checkout."""
    if isinstance(command, str):
        command = _snippet(command, legacy)
        # A restricted parent can require the native project PSDrive.
        # Keep literal directory changes inside it without enumerating ancestors.
        lead = re.match(r"""(?i)^\s*(?:cd|Set-Location)\s+(?:-LiteralPath\s+)?(["'])([^$"'\x60]+)\1(?=\s*(?:;|$))""", command)
        if lead and Path(lead[2]).is_absolute():
            target = Path(lead[2]).resolve()
            if target.is_relative_to(workspace().resolve()):
                command = command[:lead.start(2)] + os.path.relpath(target, work) + command[lead.end(2):]
    tree = visual_worktree()
    if tree is None or tree != work or tree == workspace() or not tree.is_relative_to(workspace()):
        return command
    prefix = tree.relative_to(workspace())
    if ".worktrees" not in prefix.parts or (work / prefix).exists():
        return command
    if isinstance(command, list):
        return _inspection(command, prefix)
    # Do not rewrite strings, variables, user data, paths in script bodies or a pipeline's output.
    if ".worktrees" not in command or not re.fullmatch(r"[\w./\\ \t;|,-]+", command):
        return command
    statements = []
    for statement in command.split(";"):
        first, pipe, tail = statement.partition("|")
        words = first.split()
        fixed = _inspection(words, prefix)
        if fixed == words:
            return command
        statements.append(" ".join(fixed) + (" |" + tail if pipe else ""))
    return "; ".join(statements)
