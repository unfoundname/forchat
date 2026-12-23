"""Start, measure and discard one operator-owned Windows Sandbox session."""
from __future__ import annotations

import base64
import json
import math
import os
from contextlib import suppress
from pathlib import Path, PureWindowsPath
from subprocess import DEVNULL, TimeoutExpired, list2cmdline
from sys import platform
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, sleep
from uuid import UUID, uuid4
from xml.etree.ElementTree import Element, SubElement, tostring

from . import exec as processes
from .atomic_file import ordinary_project_file, read_regular_file, write_atomic_bytes
from .installed_delivery import (
    installed_measurement_matches,
    installed_startup_processes_match,
    installer_digest,
    isolated_assertions_match,
    read_installed_screenshot,
)
from .installed_guest import (
    _finite_number,
    _invalid_constant,
    _overlaps,
    _plain_directory,
    _relative_file,
    _request_file,
    _unique_members,
    guest_diagnostic_stage,
    guest_timeout_detail,
    isolated_python_command,
    validate_guest_request,
)
from .secrets_runtime import redact_secrets
from .subproc import SandboxUnavailable


_GUEST_ROOT = PureWindowsPath(r"C:\ForChatGuest")
_MEASUREMENT_LIMIT = 8 * 1024 * 1024
_RESULT_LIMIT = 256 * 1024 * 1024
_MAX_ASSERTIONS = 2 * (60 + 1)
_CLEANUP_SECONDS = 30
_SESSION_POLL_SECONDS = 5
_SESSION_QUERY_TIMEOUT = 10


class _SessionListTimeout(SandboxUnavailable):
    """The list process timed out without providing any ownership observation."""


def _configuration(input_dir, runtime, inbox, request_name):
    config = Element("Configuration")
    for item in ("vGPU", "Networking", "AudioInput", "VideoInput", "PrinterRedirection", "ClipboardRedirection"):
        SubElement(config, item).text = "Disable"
    SubElement(config, "ProtectedClient").text = "Enable"
    folders = SubElement(config, "MappedFolders")
    for name, host, readonly in (("input", input_dir, True), ("runtime", runtime, True), ("return", inbox, False)):
        share = SubElement(folders, "MappedFolder")
        SubElement(share, "HostFolder").text = str(host)
        SubElement(share, "SandboxFolder").text = str(_GUEST_ROOT / name)
        SubElement(share, "ReadOnly").text = "true" if readonly else "false"
    command = isolated_python_command(
        _GUEST_ROOT / "runtime", "forchat.installed_guest",
        _GUEST_ROOT / "input" / request_name, _GUEST_ROOT / "return" / "result",
    )
    SubElement(SubElement(config, "LogonCommand"), "Command").text = list2cmdline(command)
    return tostring(config, encoding="unicode")


def _limited(stream, limit):
    stream.seek(0)
    value = stream.read(limit + 1)
    if len(value) > limit:
        raise SandboxUnavailable("Windows Sandbox CLI 返回内容超出上限")
    return value


def _diagnostic(stdout, stderr):
    stderr.seek(0)
    stdout.seek(0)
    output = stderr.read(1200) or stdout.read(1200)
    return redact_secrets(output.decode("utf-8", errors="replace").strip())


def _wsb(wsb, *arguments, timeout):
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        process = processes.spawn([str(wsb), *arguments, "--raw"], cwd=wsb.parent, scrub=True,
                                  stdin=DEVNULL, stdout=stdout, stderr=stderr)
        try:
            code = process.wait(timeout=timeout)
        except TimeoutExpired as exc:
            processes.kill_tree(process)
            with suppress(TimeoutExpired):
                process.wait(timeout=2)
            failure = _SessionListTimeout if arguments[0] == "list" else SandboxUnavailable
            raise failure(f"Windows Sandbox {arguments[0]} 超时") from exc
        finally:
            processes.release(process)
        if code:
            raise SandboxUnavailable(f"Windows Sandbox {arguments[0]} 失败（退出 {code}）："
                                     + _diagnostic(stdout, stderr))
        return _limited(stdout, 64 * 1024)


def _running(wsb, timeout):
    data = _wsb(wsb, "list", timeout=timeout)
    try:
        records = json.loads(data)["WindowsSandboxEnvironments"]
        if not isinstance(records, list):
            raise ValueError
        return {str(UUID(item["Id"])) for item in records}
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise SandboxUnavailable("Windows Sandbox 无法确认当前会话清单") from exc


def _remaining(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise SandboxUnavailable("Windows Sandbox 安装测量超时")
    return remaining


def _snapshot_until(wsb, deadline):
    while True:
        try:
            return _running(wsb, min(_SESSION_QUERY_TIMEOUT, _remaining(deadline)))
        except _SessionListTimeout:
            delay = deadline - monotonic()
            if delay <= 0:
                raise
            sleep(min(.2, delay))


def _wait_for_session(wsb, guest_id, deadline):
    while True:
        active = _snapshot_until(wsb, deadline)
        if active == {guest_id}:
            return
        if active:
            raise SandboxUnavailable("Windows Sandbox 未确认本轮专用来宾的身份")
        sleep(min(_SESSION_POLL_SECONDS, _remaining(deadline)))


def _wait_for_measurement(wsb, guest_id, viewer, result, deadline, stdout, stderr, *, identity=None):
    next_session_check = monotonic() + _SESSION_POLL_SECONDS
    last_timeout = None
    stage = None
    while True:
        try:
            remaining = _remaining(deadline)
        except SandboxUnavailable as exc:
            diagnostic = guest_timeout_detail(stage, identity)
            if last_timeout is not None:
                raise SandboxUnavailable("Windows Sandbox 安装测量超时，最后一次会话查询未完成"
                                         + diagnostic) from last_timeout
            if diagnostic:
                raise SandboxUnavailable(str(exc) + diagnostic) from exc
            raise
        code = viewer.poll()
        if code not in (None, 0):
            raise SandboxUnavailable(f"Windows Sandbox 桌面连接失败（退出 {code}）："
                                     + _diagnostic(stdout, stderr))
        if deadline - remaining >= next_session_check:
            measured = os.path.lexists(result / "measurement.json")
            try:
                active = _running(wsb, min(_SESSION_QUERY_TIMEOUT, remaining))
            except _SessionListTimeout as exc:
                last_timeout = exc
            else:
                if active != {guest_id}:
                    raise SandboxUnavailable("Windows Sandbox 本轮专用来宾已退出或会话身份不一致")
                last_timeout = None
                stage = guest_diagnostic_stage(result, identity) or stage
                if measured:
                    return
            next_session_check = monotonic() + _SESSION_POLL_SECONDS
        sleep(min(.2, remaining))


def _signed_inbox_sandbox():
    system = Path(os.environ.get("SystemRoot", "")) / "System32"
    executable = system / "WindowsSandbox.exe"
    powershell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if (not executable.is_absolute() or not executable.is_file()
            or executable.resolve(strict=True) != executable or not powershell.is_file()):
        raise SandboxUnavailable("缺少微软系统自带的 Windows Sandbox 客户端")
    command = ("$p=Join-Path $env:SystemRoot 'System32/WindowsSandbox.exe';"
               "$s=Get-AuthenticodeSignature -LiteralPath $p;"
               "if($s.Status -eq 'Valid' -and "
               "$s.SignerCertificate.Subject -match 'CN=Microsoft Windows|O=Microsoft Corporation')"
               "{[Console]::Write('signed')}else{exit 1}")
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    result = processes.run_simple([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                  cwd=system, scrub=True, timeout=15)
    if result.returncode or result.stdout.strip() != "signed":
        raise SandboxUnavailable("系统自带 Windows Sandbox 客户端的微软签名未核对")
    return executable


def _validate_controller(runtime, wsb):
    if platform != "win32":
        raise SandboxUnavailable("独立 Windows Sandbox 验收需要 Windows 宿主")
    if not runtime.is_absolute():
        raise SandboxUnavailable("来宾运行时需要绝对路径")
    runtime = _plain_directory(runtime)
    if not wsb.is_absolute() or wsb.name.lower() != "wsb.exe":
        raise SandboxUnavailable("需要已授权的 Windows Sandbox CLI 本机绝对路径")
    if wsb.resolve().is_relative_to(runtime):
        raise SandboxUnavailable("Windows Sandbox CLI 不得来自来宾运行时目录")
    if (ordinary_project_file(runtime, Path("python.exe")) is None
            or not any(ordinary_project_file(runtime, Path(name)) for name in (
                "forchat/installed_guest.py", "Lib/site-packages/forchat/installed_guest.py",
            ) if (runtime / name).is_file())):
        raise SandboxUnavailable("缺少已准备的 Python 和 ForChat Windows 来宾运行时")
    if wsb.is_file():
        return wsb, False
    return _signed_inbox_sandbox(), True


def check_windows_sandbox_ready(runtime, wsb, *, timeout=15):
    """Check local prerequisites and occupancy without starting a guest."""
    executable, legacy = _validate_controller(runtime, wsb)
    if legacy:
        from .installed_windows_legacy import check_legacy_idle

        check_legacy_idle(executable)
    elif _snapshot_until(executable, monotonic() + timeout):
        raise SandboxUnavailable("已有 Windows Sandbox 会话，保留现有会话")


def _validate_inputs(request_path, output_dir, runtime, wsb):
    source = _plain_directory(request_path.parent)
    _plain_directory(output_dir.parent)
    _relative_file(output_dir.name, basename=True)
    if (os.path.lexists(output_dir) or _overlaps(output_dir, source) or _overlaps(source, runtime)
            or _overlaps(output_dir, runtime)):
        raise SandboxUnavailable("来宾输入、运行时和输出目录须分离，输出目录须全新")
    if any(wsb.resolve().is_relative_to(root) for root in (source, output_dir)):
        raise SandboxUnavailable("Windows Sandbox CLI 不得来自来宾映射目录")
    _relative_file(request_path.name, basename=True)
    request = _request_file(request_path)
    formal, package, exe, _, _ = validate_guest_request(request)
    if set(source.iterdir()) != {request_path, source / package}:
        raise SandboxUnavailable("来宾输入目录只能包含本轮请求和冻结的安装器")
    installer = ordinary_project_file(source, Path(package))
    if installer is None or installer_digest(installer) != request["identity"]["installer_sha256"]:
        raise SandboxUnavailable("来宾输入安装器与冻结的 SHA-256 不一致")
    return request, exe, formal


def _publish(result, stage, output, request, exe, formal):
    path = ordinary_project_file(result, Path("measurement.json"))
    raw = read_regular_file(path, _MEASUREMENT_LIMIT) if path else None
    try:
        data = json.loads(raw or b"", object_pairs_hook=_unique_members, parse_float=_finite_number,
                          parse_constant=_invalid_constant)
    except (ValueError, TypeError) as exc:
        raise SandboxUnavailable("Windows Sandbox 未返回可读的安装测量") from exc
    if (not isinstance(data, dict) or set(data) != {"identity", "measurement"}
            or data["identity"] != request["identity"] or not installed_measurement_matches(data["measurement"])):
        raise SandboxUnavailable("Windows Sandbox 返回的测量与本轮请求不一致")
    measurement = data["measurement"]
    assertions = measurement["assertions"]
    size = len(raw)
    if len(assertions) > _MAX_ASSERTIONS or size > _RESULT_LIMIT:
        raise SandboxUnavailable("Windows Sandbox 返回的断言数量或测量产物过多")

    approved = stage / "approved"
    approved.mkdir()
    seen_screenshots = set()
    for step in assertions:
        if "screenshot" not in step:
            continue
        shot = step["screenshot"]
        if isinstance(shot, str) and shot in seen_screenshots:
            continue
        image = read_installed_screenshot(result, shot)
        if not image:
            raise SandboxUnavailable("Windows Sandbox 截图不符合冻结的路径或哈希")
        size += len(image)
        if size > _RESULT_LIMIT:
            raise SandboxUnavailable("Windows Sandbox 返回的测量和截图超过总大小上限")
        seen_screenshots.add(shot)
        write_atomic_bytes(approved / shot, image)
    if formal and measurement["ok"] and (
        not installed_startup_processes_match(measurement, request["manifest"], exe)
        or not isolated_assertions_match(approved, assertions, request["plan"])
    ):
        raise SandboxUnavailable("Windows Sandbox 缺少当前安装进程与正式断言")
    write_atomic_bytes(approved / "measurement.json", raw)
    _plain_directory(output.parent)
    if os.path.lexists(output):
        raise SandboxUnavailable("Windows Sandbox 输出目录已被其他调用占用")
    approved.rename(output)


def _run_modern_sandbox(wsb, config, result, deadline, identity):
    if _snapshot_until(wsb, deadline):
        raise SandboxUnavailable("已有 Windows Sandbox 会话，保留现有会话")
    guest_id = str(uuid4())
    viewer = None
    # Output belongs to the connection through teardown. A viewer descendant
    # can inherit the handles, so use bounded reads from files without waiting for EOF.
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        try:
            _wsb(wsb, "start", "--id", guest_id, "--config", config, timeout=_remaining(deadline))
            _wait_for_session(wsb, guest_id, deadline)
            viewer = processes.spawn([str(wsb), "connect", "--id", guest_id, "--raw"], cwd=wsb.parent,
                                     scrub=True, stdin=DEVNULL, stdout=stdout, stderr=stderr)
            _wait_for_measurement(wsb, guest_id, viewer, result, deadline, stdout, stderr, identity=identity)
        finally:
            try:
                _wsb(wsb, "stop", "--id", guest_id, timeout=_CLEANUP_SECONDS)
            except (OSError, SandboxUnavailable) as exc:
                raise SandboxUnavailable(f"Windows Sandbox 未确认销毁 {guest_id}：{exc}") from exc
            finally:
                if viewer is not None:
                    with suppress(OSError, TimeoutExpired):
                        processes.kill_tree(viewer)
                        viewer.wait(timeout=2)
                    processes.release(viewer)
    return guest_id


def run_windows_sandbox(request_path: Path, output_dir: Path, guest_runtime: Path, *,
                        wsb: Path, timeout: float) -> str:
    """Run a disposable test and publish measurements after confirmed teardown.

    The installer and the guest inspector share a guest account. Their transient
    return mapping is intended for controlled application QA.
    """
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Windows Sandbox 等待时间必须是有限的正数")
    executable, legacy = _validate_controller(guest_runtime, wsb)
    request_path, output_dir, guest_runtime = (
        request_path.absolute(), output_dir.absolute(), guest_runtime.absolute(),
    )
    request, exe, formal = _validate_inputs(request_path, output_dir, guest_runtime, executable)
    deadline = monotonic() + timeout
    with TemporaryDirectory(dir=output_dir.parent, prefix=".forchat-wsb-") as directory:
        stage = Path(directory)
        inbox = stage / "inbox"
        inbox.mkdir()
        result = inbox / "result"
        config = _configuration(request_path.parent, guest_runtime, inbox, request_path.name)
        if legacy:
            from .installed_windows_legacy import run_legacy_windows_sandbox

            guest_id = run_legacy_windows_sandbox(
                executable, config, result / "measurement.json", timeout=_remaining(deadline),
                identity=request["identity"],
            )
        else:
            guest_id = _run_modern_sandbox(executable, config, result, deadline, request["identity"])
        guest_diagnostic_stage(result, request["identity"])
        _publish(result, stage, output_dir, request, exe, formal)
    return guest_id
