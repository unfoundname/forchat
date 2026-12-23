"""Shell text and direct argv execution through the worker's scoped subprocess runner."""
from __future__ import annotations

import base64
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from forchat import subproc

from ..atomic_file import ordinary_project_file, write_atomic_text
from ..check_specs import relative_check_path
from ..command_result import (
    command_reflog_action,
    environment_preflight_enabled,
    environment_tool,
    normalize_run_command,
    project_argv,
    record_environment_blocker,
)
from ..isolation import LocalDevelopment, ProjectIsolation, current, resolve_cwd, workspace
from ..powershell_session import publish_command, worker_shell
from ..preview_spec import PREVIEW_SCHEMA
from ..primitives.git_args import powershell_inspection
from ..process_environment import has_launch_environment
from ..registry import tool
from ..run_previews import release_previews_for_install, start_preview
from ..secrets_runtime import redact_secrets
from ..tool_output import ToolOutput
from ._certificate_store import certificate_store_problem
from ._command_witness import DIAGNOSTIC, CommandWitness
from ._powershell_input import local_input
from ._process_cleanup import guarded_powershell, referenced_script_problem
from ._windows_python import powershell_python_prelude, python_fallback

DEFAULT_ALLOWLIST = {
    "python", "python3", "python.exe", "py",
    "pytest", "node", "npm", "pnpm", "yarn",
    "cargo", "go", "make", "cmake", "dotnet",
    "java", "mvn", "gradle", "adb", "git",
}


def _allowlist() -> set[str]:
    raw = os.environ.get("FORCHAT_COMMAND_ALLOWLIST")
    if raw is None:
        return DEFAULT_ALLOWLIST
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _resolve_executable(name: str) -> tuple[str | None, str | None]:
    """Resolve direct invocations without substituting a toolchain in a local checkout."""
    allowed = _allowlist()
    if not name or "\x00" in name:
        return None, "命令不能为空"
    if _local_programs():
        found = python_fallback(name, shutil.which(name))
        return (found, None) if found else (None, f"找不到可执行文件：{name}")
    raw = Path(name)
    if raw.is_absolute():
        resolved = raw.resolve()
        if resolved != Path(sys.executable).resolve():
            return None, f"不允许执行绝对路径命令：{resolved}"
        name = resolved.name
        found = str(resolved)
    else:
        found = shutil.which(name)
        if os.name == "nt" and isinstance(current(), ProjectIsolation) and name.lower() in {"node", "node.exe"}:
            # A standalone Node can start through the launcher while its install
            # directory remains unreadable to nested AppContainer processes.
            # Prefer the runtime package's sibling binary when it ships one.
            bundled_node = Path(sys.base_prefix).parent / "node" / "bin" / "node.exe"
            if bundled_node.is_file():
                found = str(bundled_node)
            elif found and (programs := os.environ.get("ProgramFiles")):
                # Windows can launch an installed executable by handle but
                # deny that same binary to its own spawned processes. Match
                # the packaged runtime already available on the shell PATH.
                packages = Path(programs) / "WindowsApps"
                for folder in os.get_exec_path():
                    candidate = Path(folder.strip('"')) / "node.exe"
                    if (candidate.is_relative_to(packages) and candidate.is_file()
                            and candidate.resolve().is_relative_to(packages)):
                        found = str(candidate)
                        break
        if name.lower() in allowed or (found and Path(found).name.lower() in allowed):
            found = python_fallback(name, found)
    if not found:
        return None, f"找不到可执行文件：{name}"
    if Path(found).name.lower() not in allowed and name.lower() not in allowed:
        if os.name == "nt" and Path(name).stem.lower() in {"cmd", "powershell", "pwsh"}:
            return None, (f"命令 {name} 不在参数数组白名单；请将 PowerShell 命令正文作为 command 字符串，"
                          "目录写在 cwd。查文件可用 glob、grep 或 read。")
        return None, (f"命令 {name} 不在白名单；可用 "
                      f"FORCHAT_COMMAND_ALLOWLIST 显式加入")
    return found, None


def _local_programs() -> bool:
    return isinstance(current(), LocalDevelopment)


SHELL_NAME = "PowerShell" if os.name == "nt" else ("Bash" if shutil.which("bash") else "/bin/sh")
_VERSION_PROBE = re.compile(r"\s*([a-zA-Z0-9]+(?:\.exe|\.cmd)?)\s+(--version|-[vV])\s*")


def _missing_tool_hint(name: str, work: Path, problem: str) -> str:
    if problem == f"找不到可执行文件：{name}" and (tool := environment_tool(name)) and work.is_dir():
        return record_environment_blocker(tool, work, "executable_missing")
    return ""


def _unavailable_version_probe(command: str, work: Path) -> str:
    if not environment_preflight_enabled() or not work.is_dir() or not (probe := _VERSION_PROBE.fullmatch(command)):
        return ""
    name, flag = probe.groups()
    tool = environment_tool(name)
    if not tool or (tool == "python" and flag == "-v"):
        return ""
    from ..process_environment import has_launch_environment

    # A host-installed pnpm gateway can satisfy a shell lookup even if the
    # executable is absent from the host PATH. Let it resolve at launch.
    if tool == "pnpm" and has_launch_environment():
        return ""
    if os.name == "nt" and "." not in name and shutil.which(name + ".ps1"):
        return ""
    _, problem = _resolve_executable(name)
    if problem and (hint := _missing_tool_hint(name, work, problem)):
        return f"错误：{problem}{hint}"
    return ""


def _project_mjs_entry(work: Path, entry: str) -> bool:
    if entry.startswith("-") or not relative_check_path(entry):
        return False
    path = Path(entry)
    if path.suffix.lower() != ".mjs":
        return False
    try:
        return ordinary_project_file(work, path) is not None
    except (OSError, RuntimeError, ValueError):
        return False


def _shell_argv(text: str, *, show_window: bool = False) -> list[str] | None:
    if os.name != "nt":
        if bash := shutil.which("bash"):
            return [bash, "--noprofile", "--norc", "-p", "-c", text]
        return ["/bin/sh", "-c", text]
    exe = _powershell_executable()
    if not exe:
        return None
    # PowerShell normally reports the last pipeline cmdlet's success. Keep the
    # native program's status even when its output was piped through Select-Object.
    status = ("\n$forchatOk = $?\n"
              "if (-not $forchatOk -and $Error.Count -gt 0) {\n"
              "  [Console]::Error.WriteLine('PowerShell error id: ' + $Error[0].FullyQualifiedErrorId)\n"
              "}\n"
              "if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
              "if (-not $forchatOk) { exit 1 }")
    window_default = ""
    if not show_window and "-nonewwindow" not in text.lower():
        window_default = "$PSDefaultParameterValues['Start-Process:WindowStyle']='Hidden'\n"
    return [exe, "-NoProfile", "-NonInteractive", "-Command",
            _powershell_startup(text) + window_default + text + status]


def _powershell_executable() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


def powershell_defaults():
    if os.name != "nt" or getattr(sys, "frozen", False):
        return {}
    return {"FORCHAT_PYTHON": sys.executable,
            "PYTHON": python_fallback("python", shutil.which("python")) or sys.executable}


def _powershell_startup(text: str) -> str:
    # Decode native tool output as UTF-8 before PowerShell pipeline filters see it.
    encoding = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
    if _local_programs():
        encoding += "$OutputEncoding = [Console]::OutputEncoding\n"
    location = "$forchatUseProjectDrive = $false\n"
    if isinstance(current(), (LocalDevelopment, ProjectIsolation)):
        # Restricted ancestors may prevent PowerShell locating the workspace on C: or D:.
        location += (
            "if ((Get-Location).ProviderPath -ne [Environment]::CurrentDirectory) {\n"
            "  $projectRoot = $env:FORCHAT_SANDBOX_WORKSPACE.TrimEnd('\\')\n"
            "  New-PSDrive -Name Project -PSProvider FileSystem -Root $projectRoot -ErrorAction Stop | Out-Null\n"
            "  $forchatUseProjectDrive = $true\n"
            "  $projectSubdir = [Environment]::CurrentDirectory.Substring($projectRoot.Length).TrimStart('\\')\n"
            "  Set-Location -LiteralPath ('Project:\\' + $projectSubdir) -ErrorAction Stop\n"
            "}\n"
        )
    return encoding + location + powershell_python_prelude(text, _allowlist(), local=_local_programs())


@tool(
    name="bash",
    description=f"本轮唯一的终端入口。当前命令文本使用 {SHELL_NAME} 语法。参数数组直接启动程序。"
                "Windows 本地开发在同一 Worker 内保留当前目录、环境变量和后台进程。"
                "安装依赖、搭脚手架、构建、测试都使用此工具。检查 exit、stdout 和 stderr 后再决定下一步。",
    params={
        "preview": PREVIEW_SCHEMA,
        "command": (f"{SHELL_NAME} 命令字符串，例如 pnpm install；或真正的 JSON 参数数组，例如 "
                    '["node","--version"]。编译、测试先保存原始输出和退出码，再按模块筛选；保留首个失败断言。'),
        "cwd": "相对工作区的目录。Windows 本地开发省略时沿用该 Worker 当前目录，首次进入分配的工作目录。",
        "timeout_seconds": "每次调用超时秒数，默认 120；本地开发可为长构建指定更长时间，其他模式最大 600",
        "shell": "通常省略，由 command 类型决定；true 指定 shell 字符串，false 要求参数数组",
        "show_window": "Windows 命令窗口默认隐藏。仅当任务明确需要用户看到命令窗口时传 true。",
        "observe_outputs": "产物文件或目录的相对路径数组。目录逐个核对实际文件并记录 SHA-256。",
        "output_contains": "仅筛选回显行的文字。在此处筛选而非用 Shell 管道，宿主先保留全局首个诊断与原始退出码。",
    },
)
@publish_command
def run_command(command: list[str] | str, cwd: str = "", timeout_seconds: float = 120,
                shell: bool | None = None, observe_outputs: list[str] | None = None,
                output_contains: str = "", show_window: bool = False, preview: dict | None = None) -> str:
    if type(show_window) is not bool:
        return "错误：show_window 必须是布尔值"
    if not isinstance(output_contains, str) or len(output_contains) > 500:
        return "错误：output_contains 须为不超过 500 字的字符串"
    try:
        command, shell = normalize_run_command(command, shell)
        if preview is not None and isinstance(command, str) and not shell:
            command = project_argv(command)
    except ValueError as exc:
        return f"错误：{exc}"
    if shell is True and not isinstance(command, str):
        return "错误：shell=true 时 command 必须是字符串"
    local = isinstance(current(), LocalDevelopment)
    session = worker_shell() if not show_window and not has_launch_environment() else None
    work, problem = resolve_cwd(cwd or (str(session.cwd) if session and session.cwd else ""))
    if problem:
        return problem
    if work is None:
        return "错误：无法确定命令工作目录"
    script: str | list[str]
    from ..automation_media import automated_launch
    if preview is not None:
        if (not isinstance(command, list) or show_window or observe_outputs or output_contains
                or type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds < float("inf")):
            return "错误：托管预览仅接受项目脚本参数数组、目录和启动超时。"
        with automated_launch():
            return start_preview(work, command, preview, timeout_seconds, _resolve_executable(command[0])[0])
    display = command if isinstance(command, str) else " ".join(command)
    if local and os.name == "nt":
        legacy = isinstance(command, str) and Path(_powershell_executable() or "").stem.lower() == "powershell"
        command = local_input(command, work, legacy=legacy)
    if isinstance(command, str):
        if shell is False or not command.strip():
            return "错误：需要非空命令；shell=false 时使用参数数组"
        script, problem = (guarded_powershell(powershell_inspection(command) or command,
                                               persistent_local=local and session is not None)
                           if os.name == "nt" else (command, None))
        if problem:
            return problem
        argv = [session.provider.provider] if session is not None else (_shell_argv(script, show_window=show_window) or [])
        if not argv or not argv[0]:
            return f"错误：找不到 {SHELL_NAME}"
    else:
        if not _local_programs():
            session = None
        elif os.name == "nt" and Path(command[0]).stem.lower() in {"taskkill", "schtasks", "cmd", "powershell", "pwsh"}:
            _, problem = guarded_powershell(display)
            if problem:
                return problem
    if os.name == "nt" and (problem := certificate_store_problem(command)):
        return problem
    managed_env = {}
    if os.name == "nt" and isinstance(command, str) and isinstance(current(), (LocalDevelopment, ProjectIsolation)):
        if problem := referenced_script_problem(command, work, workspace()):
            return problem
    if session is None and isinstance(command, str) and (problem := _unavailable_version_probe(command, work)):
        return problem
    if isinstance(command, list) and session is not None:
        # The persistent shell resolves the current PATH. Pass arguments as data;
        # never interpolate untrusted argument strings into PowerShell source.
        argv = [session.provider.provider]
        script = command
    elif isinstance(command, list):
        name = command[0].lower()
        runtime = work / "node_modules/.forchat-runtime"
        if (isinstance(current(), ProjectIsolation) and name in {"node", "node.exe", "pnpm"}
                and name in _allowlist() and runtime.resolve() == runtime
                and (runtime / "inputs.sha256").is_file() and (runtime / "node.exe").is_file()
                and (name != "pnpm" or (runtime / "pnpm/bin/pnpm.cjs").is_file())):
            argv = [str(runtime / "node.exe")]
            from ..isolation import package_caches

            temporary = workspace().resolve() / ".forchat-sandbox-tmp"
            cache = temporary / "package-cache"
            for key, directory in package_caches(temporary).items():
                path = Path(directory)
                if path.resolve() != path:
                    return "错误：受管包缓存路径经过链接"
                path.mkdir(parents=True, exist_ok=True)
                managed_env[key] = str(path)
            if name == "pnpm":
                from ..electron_build_cache import prepare_resource_editor
                try:
                    prepare_resource_editor(work, cache / "electron-builder", command)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    return f"错误：受管 Electron 资源工具未就绪：{exc}"
                # Older app-builder identifies JS executables by .js. pnpm
                # advertises require.main.filename in npm_execpath to children.
                entry = runtime / "pnpm/bin/forchat-pnpm.js"
                if entry.resolve() != entry:
                    return "错误：受管 pnpm 入口路径经过链接"
                launcher = ("const path = require('node:path');\n"
                            "process.env.PATH = path.dirname(process.execPath) + path.delimiter + process.env.PATH;\n"
                            "process.env.npm_node_execpath = process.execPath;\n"
                            "require('./pnpm.cjs');\n")
                if not entry.exists() or entry.read_text("utf8") != launcher:
                    write_atomic_text(entry, launcher)
                argv.append(str(entry))
            elif os.name == "nt" and len(command) > 1 and _project_mjs_entry(work, command[1]):
                # Native ESM realpath can walk inaccessible drive ancestors before a preload can adapt it.
                argv.append("--preserve-symlinks")
            argv.extend(command[1:])
        else:
            exe, problem = _resolve_executable(command[0])
            if problem:
                hint = _missing_tool_hint(command[0], work, problem) if name in _allowlist() else ""
                return f"错误：{problem}{hint}"
            argv = [exe, *command[1:]]
    try:
        timeout = float(timeout_seconds)
        if not math.isfinite(timeout):
            raise ValueError
        timeout = max(1.0, timeout)
        if not local:
            timeout = min(600.0, timeout)
    except (TypeError, ValueError, OverflowError):
        timeout = 120.0

    limit = subproc.effective_memory_mb()
    # pnpm otherwise creates a V8 worker pool based on host CPU count, even in a
    # low-memory Job Object. This also covers pnpm invoked inside a build script.
    defaults = managed_env
    defaults.update(powershell_defaults())
    if limit > 0:
        defaults["PNPM_MAX_WORKERS"] = str(min(max(1, (os.cpu_count() or 2) - 1), max(1, limit // 512)))
    try:
        project_shell = isinstance(command, str) and isinstance(current(), ProjectIsolation)
        witness = CommandWitness(work, observe_outputs, local or project_shell or bool(observe_outputs) or bool(output_contains),
                                 filtered=bool(output_contains))
    except (ValueError, OSError, RuntimeError) as exc:
        return f"错误：无法准备命令取证：{exc}"
    release_previews_for_install(work, command)
    if witness.temp:
        defaults["FORCHAT_COMMAND_WITNESS"] = str(witness.temp)
    if action := command_reflog_action():
        defaults["GIT_REFLOG_ACTION"] = action
    started = time.monotonic()
    try:
        with automated_launch():
            if session is not None:
                proc = session.execute(script, work, timeout, defaults)
            else:
                proc = subproc.run(argv, cwd=work, timeout=timeout, env_defaults=defaults,
                                   show_window=show_window)
    except subprocess.TimeoutExpired as exc:
        lines = [f"错误：命令超时（>{exc.timeout:g}s），检查最后到达的阶段及子进程状态"]
        for label, stream in (("stdout", exc.output), ("stderr", exc.stderr)):
            if stream:
                value = stream.decode("utf-8", errors="replace") if isinstance(stream, bytes) else stream
                lines.append(label + ":\n" + redact_secrets(value))
        return "\n".join(lines) + witness.finish(status="timeout", stdout=exc.output, stderr=exc.stderr)
    except subproc.Cancelled:
        return "错误：已取消（worker 被停止）" + witness.finish(status="cancelled")
    except subproc.SandboxUnavailable as exc:
        return f"错误：沙箱不可用，命令未执行：{exc}" + witness.finish(status="sandbox_unavailable")
    except (OSError, RuntimeError, ValueError) as exc:
        return f"错误：无法执行 {argv[0]}：{exc}" + witness.finish(status="launch_error")

    earlier = getattr(proc, "earlier_exits", [])
    observations = witness.finish(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr,
                                  earlier_exits=earlier)
    value = {"cwd":str(work), "exit_code":proc.returncode, "earlier_exits":list(earlier), "stdout":"", "stderr":""}
    text = [f"$ {display}", f"cwd={work}", f"exit={proc.returncode}"]
    if any(earlier):
        text.append(f"前序命令退出码 {earlier}，请检查失败步骤。")
    for label, output in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        if output:
            if output_contains:
                raw = output.splitlines()
                first = next((line for line in raw if line.strip()), "")
                first_error = next((line for line in raw if DIAGNOSTIC.search(line)), "")
                matches = [line for line in raw if output_contains.casefold() in line.casefold()]
                text.append(f"{label}: {len(raw)} 行，匹配 {len(matches)} 行。首个非空行：{first[:1000]}")
                if first_error and first_error != first:
                    text.append("全局诊断：" + first_error[:1200])
                output = "\n".join(matches)
            if output:
                value[label] = output
                text.append(label + ":\n" + output)
    diagnostics = ((proc.stdout or "") + "\n" + (proc.stderr or "")).lower()
    if project_shell and proc.returncode and all(
        marker in diagnostics for marker in ("ntcreatedirectoryobject", "msys", "0xc0000022")
    ):
        text.append("诊断：Windows AppContainer 拒绝 Git Bash 初始化，命令正文未执行。"
                    "请将此项作为运行环境阻塞回执，同一环境中重试无效。")
    if proc.returncode and (not diagnostics.strip() or "ParserError:" in (proc.stderr or "")):
        remaining = timeout - (time.monotonic() - started)
        if (os.name == "nt" and isinstance(command, str) and proc.returncode == 1
                and remaining > 0.2 and len(command.encode("utf-8")) <= 12000):
            # Some PowerShell parse failures return exit 1 with no diagnostic at
            # all or point into the host footer. Parse only the original source as data.
            source = base64.b64encode(command.encode("utf-8")).decode("ascii")
            parser = (
                f"$s=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{source}'));"
                "$t=$null;$e=$null;$null=[Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e);"
                "if($e.Count){[Console]::WriteLine(('{0} (line {1}, column {2})' -f $e[0].ErrorId,"
                "$e[0].Extent.StartLineNumber,$e[0].Extent.StartColumnNumber))}"
            )
            try:
                parsed = subproc.run([argv[0], "-NoProfile", "-NonInteractive", "-Command", parser],
                                     cwd=work, timeout=min(remaining, 5))
            except (OSError, subproc.SandboxUnavailable, subprocess.TimeoutExpired):
                parsed = None
            if parsed and parsed.returncode == 0 and parsed.stdout.strip():
                text.append("PowerShell 语法诊断：" + parsed.stdout.strip())
                return ToolOutput("\n".join(text) + observations, value)
    if proc.returncode and not diagnostics.strip():
        text.append("诊断：命令非零，回执没有标准输出或错误输出。先读取已重定向的日志；"
                    "没有日志时单独运行失败步骤，保留首个诊断，再筛选文件或用例。")
    if proc.returncode and any(marker in diagnostics for marker in (
        "out of memory", "array buffer allocation failed", "err_pnpm_err_memory_allocation_failed",
    )):
        quota = f"当前子进程内存限额为 {limit} MB。" if limit > 0 else ""
        text.append("诊断：进程内存耗尽。" + quota + "核对工具自身并行度和实际工作集；相同配置不要重复安装。")
    if proc.returncode and "ERR_PNPM_IGNORED_BUILDS" in ((proc.stdout or "") + (proc.stderr or "")):
        text.append("诊断：pnpm 已阻止依赖的构建脚本。核对被点名的包、版本和项目已有授权，"
                    "按当前 pnpm 版本的项目配置应用该授权，再验证实际可执行文件。")
    if os.name == "nt" and proc.returncode == 4551:
        text.append("诊断：Windows 应用控制拒绝执行。记录可执行路径、时间和 CodeIntegrity 事件，"
                    "由已预配的隔离目标完成运行验收。相同策略下不重复启动或等待用户确认。")
    return ToolOutput("\n".join(text) + observations, value)
