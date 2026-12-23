"""Normalize arguments for both Git policy checks and execution."""
from __future__ import annotations

import json
import re
import shlex


_ALLOWED_GIT_COMMANDS = {
    "status", "diff", "log", "show", "add", "commit", "branch",
    "checkout", "switch", "worktree", "rev-parse", "ls-files", "ls-tree", "stash", "merge", "merge-base", "cat-file",
}

_POWERSHELL_GIT_SEGMENT = re.compile(
    r'''[ \t]*(git(?:[ \t]+(?:--format="[A-Za-z0-9% ._<>-]{1,240}"|[A-Za-z0-9_.:/=-]+))+)'''
    r"((?:[ \t]*\|[ \t]*(?:Select-String[ \t]+-Pattern[ \t]+'[^'\r\n]{1,240}'"
    r"|Select-Object[ \t]+-First[ \t]+[1-9][0-9]{0,3}))*)"
    r"([ \t]*\|[ \t]*Out-String)?"
    r"[ \t]*(;|\Z)", re.IGNORECASE,
)
_POWERSHELL_ANCESTOR_STATUS = re.compile(r'[ \t]*(?i:echo)[ \t]+"ancestor-exit=\$\?"[ \t]*')

_HASH_PATH = r"[A-Za-z0-9_.-]+(?:[\\/][A-Za-z0-9_.-]+)*"
_HASH_PATHS = rf"{_HASH_PATH}(?:,{_HASH_PATH})*"
_POWERSHELL_HASH_SEGMENT = re.compile(
    r"[ \t]*(\()?Get-FileHash[ \t]+"
    rf"(?:-Algorithm[ \t]+SHA256[ \t]+({_HASH_PATHS})|({_HASH_PATHS})[ \t]+-Algorithm[ \t]+SHA256)"
    r"(\)\.Hash|[ \t]*\|[ \t]*(?:Select-Object[ \t]+-ExpandProperty[ \t]+Hash"
    r"|Format-Table[ \t]+-AutoSize[ \t]+Path,Hash))?"
    r"[ \t]*(;|\Z)", re.IGNORECASE,
)


def git_arguments(value: object) -> list[str]:
    if isinstance(value, str) and value.lstrip().startswith("["):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("git args 的 JSON 数组格式不正确") from exc
    elif isinstance(value, str):
        lexer = shlex.shlex(value, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        # The string form accepts quoted groups without treating Windows path
        # separators as shell escapes. Arrays can express literal quotes.
        lexer.escape = ""
        try:
            value = list(lexer)
        except ValueError as exc:
            raise ValueError("git args 中的引号未闭合") from exc
    if not isinstance(value, list) or any(not isinstance(arg, str) or "\x00" in arg for arg in value):
        raise ValueError("git args 必须是一个命令字符串或字符串数组")
    return value


def git_tool_preflight(value: object) -> tuple[list[str], str]:
    """Normalize the Git tool request or return its deterministic pre-launch rejection."""
    try:
        parts = git_arguments(value)
    except ValueError as exc:
        return [], f"错误：{exc}"
    if not parts:
        return [], f"错误：需要参数，可用子命令：{', '.join(sorted(_ALLOWED_GIT_COMMANDS))}"
    if parts[:1] == ["--no-pager"]:
        parts = parts[1:]
        if not git_query(parts):
            return parts, "错误：--no-pager 仅支持只读 Git 查询。"
    command = parts[0]
    if command == "-C":
        return parts, "错误：目录请放在 git 工具的 cwd 字段；args 从 log、status 等子命令开始。"
    if command not in _ALLOWED_GIT_COMMANDS:
        hint = {
            "-c": "提交身份由宿主预配，请直接调用 commit 子命令。",
            "reset": "核对 status 和 diff，保留原工作树；需要新基准时由宿主分配新树。",
            "cherry-pick": "核对切片 HEAD，使用 merge 合入已签收的提交。",
            "rm": "核对目标和授权；工作树重试交给宿主处理。",
        }.get(command, "")
        return parts, f"错误：子命令 {command} 不在白名单，可用：{', '.join(sorted(_ALLOWED_GIT_COMMANDS))}。{hint}"
    usage = {
        "ls-tree": "使用 ls-tree [-r] [-l|--long|--name-only] <分支或提交> [-- 相对路径]。",
        "cat-file": "用 cat-file -t HEAD 查询对象类型，或用 cat-file -s HEAD:<相对路径> 查询文件大小。",
        "merge-base": "使用 merge-base [--is-ancestor] <提交> <提交> 查询共同起点。",
    }
    if command in usage and not git_query(parts):
        return parts, f"错误：{usage[command]}"
    return parts, ""


def _inspection_command(parts: list[str]) -> list[str]:
    if parts[:1] == ["--no-pager"]:
        parts = parts[1:]
    if parts[:2] == ["-c", "core.pager=cat"]:
        parts = parts[2:]
    return parts


def direct_git_update(command):
    """Catch an accidental direct Git mutation early. The commit gate remains authoritative."""
    try:
        words = iter(git_arguments(command))
    except ValueError:
        return False
    exe = next(words, "").replace("\\","/").rsplit("/",1)[-1].casefold()
    if exe not in ("git","git.exe"):
        return False
    for word in words:
        if word in ("-c", "-C", "--git-dir", "--work-tree"):
            next(words, None)
        elif not word.startswith("-"):
            return word.rstrip(";&|").casefold() in {
                "add", "commit", "merge", "rebase", "reset", "cherry-pick", "revert", "push"}
    return False


def _display_format(option: str) -> bool:
    return 9 < len(option) <= 249 and "\n" not in option and "\r" not in option


def _log_query(options: list[str]) -> bool:
    arguments = iter(options)
    formatted = False
    for arg in arguments:
        if arg == "-n":
            if not re.fullmatch(r"[1-9][0-9]{0,8}", next(arguments, "")):
                return False
        elif arg.startswith("--format="):
            if formatted or not _display_format(arg):
                return False
            formatted = True
        elif (arg not in {"--oneline", "--all", "--branches", "--graph", "--decorate", "--stat"}
              and not (re.fullmatch(r"-[1-9][0-9]*", arg) or _plain_ref(arg) or _plain_range(arg))):
            return False
    return True


def git_query(parts: list[str]) -> bool:
    """Recognize ordinary inspection forms. Unknown options remain potential writes."""
    parts = _inspection_command(parts)
    if not parts:
        return False
    command, *options = parts
    if command in {"status", "diff", "log"} and "--" in options:
        separator = options.index("--")
        if not all(_tree_path(path.replace("\\", "/")) for path in options[separator + 1:]):
            return False
        options = options[:separator]
    if command == "status":
        return all(arg in {"--porcelain", "--porcelain=v1", "--porcelain=v2", "--short",
                           "-s", "--branch", "-b", "--untracked-files", "-u", "--ignored"}
                   or re.fullmatch(r"(?:--untracked-files=|-u)(?:no|normal|all)|--ignored=(?:no|traditional|matching)",
                                   arg) for arg in options)
    if command == "worktree":
        return options in (["list"], ["list", "-v"], ["list", "--verbose"],
                           ["list", "--porcelain"], ["list", "--porcelain", "-z"])
    if command == "branch":
        if not options or options == ["--show-current"]:
            return True
        listing = {"-a", "--all", "-r", "--remotes", "--list"}
        verbose = {"-v", "-vv", "--verbose"}
        modes = sum(arg in listing for arg in options)
        verbosity = sum(arg in verbose for arg in options)
        formats = [arg for arg in options if arg.startswith("--format=")]
        patterns = [arg for arg in options if arg not in listing and arg not in verbose and arg not in formats]
        if patterns and ("--list" not in options or len(patterns) > 16 or not all(
                re.fullmatch(r"[\w*?][\w./*?-]{0,248}", pattern) and ".." not in pattern for pattern in patterns)):
            return False
        return (modes <= 1 and verbosity <= 1 and modes + verbosity > 0
                and len(formats) <= 1
                and all(_display_format(arg) for arg in formats))
    if command == "merge-base":
        refs = options[1:] if options[:1] == ["--is-ancestor"] else options
        return len(refs) == 2 and all(_plain_ref(ref) for ref in refs)
    if command == "cat-file":
        if len(options) != 2 or options[0] not in {"-s", "-t"}:
            return False
        operand = options[1]
        return _tree_object(operand) or (options[0] == "-t" and bool(_plain_ref(operand)))
    if command == "ls-tree":
        flags = {"-r", "-t", "-d", "--name-only", "-l", "--long"}
        separator = options.index("--") if "--" in options else len(options)
        operands = [arg for arg in options[:separator] if arg not in flags]
        if not operands or not _plain_ref(operands[0]):
            return False
        if separator < len(options) and len(operands) != 1:
            return False
        paths = operands[1:] + options[separator + 1:]
        return all(_tree_path(path) for path in paths)
    if command == "rev-parse":
        if options[:1] == ["--verify"]:
            options = options[1:]
            return len(options) == 1 and bool(_plain_ref(options[0]) or _tree_object(options[0]))
        flags = {"--show-toplevel", "--abbrev-ref", "--short"}
        return bool(options) and all(arg in flags or _plain_ref(arg) or _tree_object(arg) for arg in options)
    if command == "log":
        return _log_query(options)
    if command == "show":
        refs = [arg for arg in options if _plain_ref(arg) or _plain_range(arg) or _tree_object(arg)]
        formats = [arg for arg in options if arg.startswith("--format=")]
        flags = {"--stat", "--patch", "-p", "--oneline", "--name-only", "--name-status",
                 "--no-ext-diff", "--no-textconv"}
        return (len(refs) == 1 and len(formats) <= 1 and all(_display_format(arg) for arg in formats)
                and all(arg in refs or arg in flags or arg in formats or re.fullmatch(r"--unified=[0-9]{1,3}", arg)
                        for arg in options))
    if command == "diff":
        flags = {"--stat", "--shortstat", "--check", "--name-only", "--name-status", "--cached", "--staged",
                 "--no-ext-diff", "--no-textconv"}
        operands = [arg for arg in options if arg not in flags]
        return (len(operands) == 1 and bool(_plain_range(operands[0]))) or (
            len(operands) <= 2 and all(_plain_ref(ref) for ref in operands)
        )
    return False


def git_scoped_stash_push(parts: list[str]) -> bool:
    """Recognize the slice-local push used to save tracked and untracked edits."""
    return (len(parts) == 5 and parts[:4] == ["stash", "push", "-u", "-m"]
            and bool(re.fullmatch(r"[\w][\w .-]{0,119}", parts[4])))


def git_inspection_arguments(parts: list[str]) -> list[str]:
    command, *options = _inspection_command(parts)
    if command in {"log", "show", "diff"}:
        options = ["--no-ext-diff", "--no-textconv", *options]
    return ["--no-optional-locks", "--no-pager", "-c", "core.fsmonitor=false", command, *options]


def powershell_inspection(command: object) -> str | None:
    """Recognize static Git and SHA-256 file queries. Leave other shell syntax opaque."""
    if not isinstance(command, str) or not 0 < len(command) <= 4000:
        return None
    statements = []
    position = 0
    ancestry_query = False
    while position < len(command):
        if match := _POWERSHELL_GIT_SEGMENT.match(command, position):
            query, filters, formatter, _ = match.groups()
            parts = git_arguments(query)[1:]
            if not git_query(parts) or ('"' in query and _inspection_command(parts)[0] != "show"):
                return None
            # Keep the validated display format a single literal, including spaces and angle brackets.
            arguments = " ".join(f"'{arg}'" if arg.startswith("--format=") else arg
                                 for arg in git_inspection_arguments(parts))
            out_string = " | Microsoft.PowerShell.Utility\\Out-String" if formatter else ""
            statements.append(f"git {arguments}{filters}{out_string}")
            ancestry_query = not (filters or formatter) and _inspection_command(parts)[:2] == ["merge-base", "--is-ancestor"]
            position = match.end()
        elif match := _POWERSHELL_HASH_SEGMENT.match(command, position):
            opening, first, last, filters, _ = match.groups()
            filters = filters or ""
            paths = (first or last).split(",")
            if bool(opening) != filters.startswith(")") or not all(_tree_path(p.replace("\\", "/")) for p in paths):
                return None
            literals = ",".join(f"'{path}'" for path in paths)
            statements.append(f"{opening or ''}Microsoft.PowerShell.Utility\\Get-FileHash -Algorithm SHA256 -LiteralPath {literals}{filters}")
            ancestry_query = False
            position = match.end()
        elif ancestry_query and _POWERSHELL_ANCESTOR_STATUS.fullmatch(command, position):
            # Report the immediately preceding Git status; Write-Output leaves $LASTEXITCODE intact.
            statements.append('Microsoft.PowerShell.Utility\\Write-Output "ancestor-exit=$?"')
            position = len(command)
        else:
            return None
    return "; ".join(statements) if statements else None


def _plain_ref(value):
    return re.fullmatch(r"[\w][\w./-]*(?:[~^][0-9]*)*", value) and ".." not in value


def _plain_range(value):
    refs = re.split(r"\.{2,3}", value)
    return len(refs) == 2 and all(_plain_ref(ref) for ref in refs)


def _tree_path(path):
    return re.fullmatch(r"[\w.][\w ./-]*", path) and ".." not in path.split("/")


def _tree_object(value: str) -> bool:
    ref, _, path = value.partition(":")
    return bool(_plain_ref(ref) and _tree_path(path))


def git_failure(result: str) -> bool:
    return result.startswith("错误：") or re.match(r"^\[exit code -?[1-9]\d*\]", result) is not None


def git_fast_forward_aborted(parts: list[str], result: str) -> bool:
    """Recognize the native refusal before a fast-forward can change candidate files."""
    if len(parts) != 3 or parts[:2] != ["merge", "--ff-only"] or not _plain_ref(parts[2]):
        return False
    code, _, stderr = result.partition("\n\n[stderr]\n")
    lines = stderr.splitlines()
    return (code == "[exit code 128]" and bool(lines)
            and lines[-1] == "fatal: Not possible to fast-forward, aborting."
            and all(line.startswith("hint:") for line in lines[:-1]))
