"""Guard common Windows test-app cleanup commands against terminating the host desktop."""
import ast
import re
from pathlib import Path

from ..atomic_file import read_regular_file

_SCRIPT = re.compile(r"""(?ix)\b(?:powershell|pwsh)(?:\.exe)?\s+[^;|\n]*?-file\s+(?:"([^"]+)"|'([^']+)'|([^\s;|]+))""")
_POLL = re.compile(r"(?is)\b(?:for|while|do)\s*(?:\([^{}]*\)\s*)?\{[^\n]*(?:\n[^\n]*){0,3}?\bnode(?:\.exe)?\s+-e\s+[^\n]*?['\"]/json/version['\"]")


def probe_problem(text: str) -> str | None:
    if re.search(r"(?i)\b(?:schtasks(?:\.exe)?\b[^;\r\n|]*?/(?:create|run)\b|"
                 r"(?:register|start)-scheduledtask\b)", text):
        return "错误：项目预览由宿主验收工具启动。Worker 不得创建或启动 Windows 计划任务来保持预览。"
    if _POLL.search(text):
        return ("错误：不能在轮询循环里反复启动 Node 检查浏览器调试端口。"
                "请用一个进程轮询，每次请求设超时，关闭连接后再重试，总截止后回收本次子进程。")
    return None


def referenced_script_problem(command: str, cwd: Path, root: Path) -> str | None:
    for match in _SCRIPT.finditer(command):
        literal = next(value for value in match.groups() if value is not None)
        path = (cwd / literal).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            continue
        try:
            data = read_regular_file(path, 2**20)
            if data is None:
                return "错误：无法检查 PowerShell 脚本：" + literal
            encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            source = data.decode(encoding, errors="replace")
        except OSError as exc:
            return f"错误：无法读取 PowerShell 脚本 {literal}：{exc}"
        if issue := probe_problem(source):
            return f"{literal}：{issue}"
        if _RAW_STOP.search(source) or re.search(r"(?i)\bGet-Process\b[^\n]*\|[^\n]*\bStop-Process\b", source):
            return f"{literal}：{GUIDANCE}"
    return None


_STOP = re.compile(r"(?i)(?<![\w-])(?:stop-process|spps|kill)(?![\w-])")
_RAW_STOP = re.compile(
    r"(?i)(?:\.\s*(?:kill|closemainwindow)\s*\(|\btaskkill(?:\.exe)?\b|"
    r"\\stop-process\b|\b(?:stop-process|spps|kill)\s+(?:-(?:name|inputobject)\b|(?:-id\s+)?\d+\b))"
)

GUIDANCE = ("请用 $p = Start-Process ... -PassThru 启动，用 Stop-Process -Id $p.Id 清理。"
            "本地常驻 PowerShell 可跨命令清理本会话启动的进程。禁止按名称或批量终止桌面进程。")
_SINGLE_TARGET = re.compile(r"(?im)(?:^|(?<=;))[ \t]*Stop-Process\s+-Id\s+\d+(?=\s*(?:-[a-z]|;|$))")
_NESTED = re.compile(r"(?i)\b(?:powershell|pwsh|cmd|iex|invoke-expression|invoke-command|start-job)\b")
_LAUNCHED = re.compile(r"(?im)(?:^|;)[ \t]*(\$\w+)\s*=\s*Start-Process\b[^;\r\n]*?-PassThru\b")
_LOCAL_KILL = re.compile(r"(?im)(?:^|(?<=[;{]))([ \t]*)(\$\w+)\.Kill\(\)(?=\s*(?:;|}|$))")


def _python_search_terms(body):
    """Mask only the old, literal argument of a source-edit replacement for inspection."""
    try:
        parsed = ast.parse(body)
    except (SyntaxError, ValueError, RecursionError):
        return body
    lines = body.encode("utf8").splitlines(keepends=True)
    for call in ast.walk(parsed):
        if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute)
                or call.func.attr != "replace" or len(call.args) not in (2,3)):
            continue
        term = call.args[0]
        if (not isinstance(term, ast.Constant) or not isinstance(term.value, str)
                or term.end_col_offset is None or term.lineno != term.end_lineno or not _RAW_STOP.search(term.value)):
            continue
        line = lines[term.lineno-1]
        lines[term.lineno-1] = (line[:term.col_offset] + b" " * (term.end_col_offset-term.col_offset)
                                + line[term.end_col_offset:])
    return b"".join(lines).decode("utf8")


def _inspect_script_literal(match):
    """A JS ChildProcess returned by spawn owns its child. Never exempt process.kill(pid)."""
    source = match[0]
    # A literal fixture being written to a JS/TS source file may contain a
    # *template string* for a test teardown. Its text is not a shell command.
    tail = match.string[match.end():]
    if re.match(r"(?i)[ \t]*\|[ \t]*python(?:\.exe)?[ \t]+-[ \t]*(?:\r?\n|$)", tail):
        return source[:2]+_python_search_terms(source[2:-2])+source[-2:]
    if re.match(r"(?i)[ \t]*\|[ \t]*(?:Set-Content|Add-Content|Out-File)\b[^;|\r\n]*\.[cm]?[jt]sx?\b", tail):
        # A JS child handle in a single-quoted here-string written as source
        # is not a PowerShell process handle. Keep inspecting executable text,
        # process.kill(pid), taskkill and the rest of the pipeline.
        if re.search(r"""require\(['"](?:node:)?child_process['"]\)""", source):
            source = re.sub(r"""\b(?!process\b)\w+\.kill\((?:['"]SIG(?:TERM|KILL)['"])?\)""", "", source)
            # A cleanup fixture can stop the child created in that fixture.
            # Keep arbitrary PIDs, shell commands and image names subject to the guard.
            for lib in re.findall(r"""\bconst\s+(\w+)\s*=\s*require\(['"](?:node:)?child_process['"]\)""",source):
                for handle in re.findall(rf"\bconst\s+(\w+)\s*=\s*{lib}\.spawn\(",source):
                    source = re.sub(
                        rf"""\b{lib}\.spawnSync\(['"]taskkill['"],\s*\[\s*['"]/PID['"],\s*String\({handle}\.pid\)"""
                        r"""(?:,\s*['"]/(?:T|F)['"]){0,2}\s*\]""", "", source)
        source = re.sub(r"`[^`$]*`", lambda s: re.sub(r"\b\w+\.\w+\.kill\(\)", "", s[0]), source)
    if not re.search(r"""import\s*\{\s*spawn\s*\}\s*from\s*['"]node:child_process['"]""", source):
        return source
    children = set(re.findall(r"\bconst\s+(\w+)\s*=\s*spawn\(", source)) - {"process"}
    return re.sub(r"""\b(\w+)\.kill\((?:['"]SIG(?:TERM|KILL)['"])?\)""",
                  lambda call: "" if call[1] in children else call[0], source)


def _local_cleanup(text):
    # Retain the original script verbatim for JS literals. Only a PowerShell
    # process handle from Start-Process is translated to the checked function.
    launches = {m[1].lower(): m.start() for m in _LAUNCHED.finditer(text)}
    def checked_stop(call):
        if launches.get(call[2].lower(), len(text)) < call.start():
            return f"{call[1]}Stop-Process -Id {call[2]}.Id"
        return call[0]
    if not _NESTED.search(text) and "@'" not in text and '@"' not in text:
        text = _LOCAL_KILL.sub(checked_stop, text)
    checked = re.sub(r"(?ms)@'\r?\n.*?^'@", _inspect_script_literal, text)
    if not _NESTED.search(checked):
        checked = _SINGLE_TARGET.sub("", checked)
    return text, checked

# Keep an opened handle while checking parentage so the numeric PID cannot
# be recycled between the check and termination. PowerShell owns this child.
_OWNED_STOP = r"""
function Stop-Process {
    [CmdletBinding()]
    param([Parameter(Mandatory=$true,Position=0)][int]$Id, [switch]$Force)
    $ErrorActionPreference = 'Stop'
    $owned = Get-Process -Id $Id -ErrorAction SilentlyContinue
    if ($null -eq $owned) { return }
    try {
        $null = $owned.Handle
        if ($owned.HasExited) { return }
        $row = Get-CimInstance Win32_Process -Filter "ProcessId=$Id"
        # A local package runner may own the actual preview process. Follow
        # live parents only, checking creation times to reject recycled PIDs.
        $seen = [System.Collections.Generic.HashSet[uint32]]::new()
        while ($null -ne $row -and $row.ProcessId -ne $PID -and $row.ParentProcessId -gt 0) {
            if (!$seen.Add($row.ProcessId)) { break }
            if (!$forchatDescendants -and $row.ParentProcessId -ne $PID) { break }
            $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($row.ParentProcessId)"
            if (!$parent -or !$parent.CreationDate -or !$row.CreationDate -or
                $parent.CreationDate -gt $row.CreationDate) { break }
            if ($parent.ProcessId -eq $PID) {
                $owned.Kill()
                return
            }
            $row = $parent
        }
        throw "ForChat 拒绝终止 PID $Id：无法确认进程属于当前 Worker 会话。"
    } finally { $owned.Dispose() }
}
"""


def guarded_powershell(text: str, *, persistent_local=False) -> tuple[str, str | None]:
    if issue := probe_problem(text):
        return "", issue
    # A disposable Electron application directory can open a blocking native
    # error dialog even when the PowerShell host itself has no visible window.
    if (re.search(r"\bStart-Process\b", text, re.I)
            and re.search(r"\belectron\.exe\b", text, re.I)
            and re.search(r"[\\/](?:\.probe|__preview__)(?=[\\/'\";\s]|$)", text, re.I)
            and re.search(r"-ArgumentList\s+(?:['\"]--[^'\"]+['\"]\s*,\s*)*['\"]\.['\"]", text, re.I)):
        return "", ("错误：临时 Electron 探针可能弹出阻塞窗口。请使用项目交付的可运行候选和对应页面入口；"
                    "入口未就绪时向统筹交回缺失条件，继续其他可验证项。")
    checked = text
    if persistent_local and _RAW_STOP.search(text):
        text, checked = _local_cleanup(text)
    if _RAW_STOP.search(checked):
        return "", "错误：" + GUIDANCE
    if not _STOP.search(text):
        return text, None
    mode = "$true" if persistent_local else "$false"
    return f"$forchatDescendants = {mode}\n" + _OWNED_STOP + "\n" + text, None
