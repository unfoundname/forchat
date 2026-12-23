"""Send a frozen install case to a trusted Windows Sandbox controller over SSH."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from contextlib import suppress
from pathlib import Path, PureWindowsPath
from subprocess import PIPE, TimeoutExpired
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event, Timer

from . import exec as processes
from .atomic_file import (
    open_resolved_file,
    ordinary_project_file,
    read_regular_file,
    write_atomic_text,
)
from .installed_delivery import (
    installed_measurement_matches,
    installer_digest,
    read_installed_screenshot,
)
from .installed_guest import validate_guest_request
from .project_deploy_transport import pinned_ssh_argv
from .secrets_runtime import redact_secrets

_JSON_LIMIT = 8 * 1024**2
_INSTALLER_LIMIT = 2 * 1024**3
_SCREENSHOT_LIMIT = 32 * 1024**2
_RESULT_LIMIT = 256 * 1024**2
_BLOCK = 1024**2
_SHOT = re.compile(r"artifacts/[a-f0-9]{64}\.png")
_GUEST_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")


def _encoded(record):
    data = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if not 0 < len(data) <= _JSON_LIMIT:
        raise ValueError("安装控制记录超过大小上限")
    return len(data).to_bytes(8, "big") + data


def _read_record(stream):
    length = stream.read(8)
    limit = int.from_bytes(length, "big")
    if len(length) != 8 or not 0 < limit <= _JSON_LIMIT:
        raise ValueError("安装控制记录帧长度无效")
    data = stream.read(limit)
    if len(data) != limit:
        raise ValueError("安装控制记录在传输期间截断")
    record = json.loads(data)
    if not isinstance(record, dict):
        raise ValueError("安装控制记录格式无效")
    return record


def _copy_exact(source, dest, size):
    remaining = size
    fingerprint = hashlib.sha256()
    while remaining:
        data = source.read(min(remaining, _BLOCK))
        if not data:
            raise ValueError("安装器在传输期间截断")
        dest.write(data)
        fingerprint.update(data)
        remaining -= len(data)
    return fingerprint.hexdigest()


def _declared_screenshots(measurement):
    paths = set()
    for row in measurement["assertions"]:
        if "screenshot" not in row:
            continue
        name = row["screenshot"]
        if not isinstance(name, str) or not _SHOT.fullmatch(name):
            raise ValueError("安装测量中的截图路径无效")
        paths.add(name)
    if len(paths) > 120:
        raise ValueError("安装测量超过截图数量上限")
    return sorted(paths)


def _write_request(stream, request):
    manifest = request["manifest"]
    installer = Path(manifest["installer"])
    if not installer.is_absolute() or installer.resolve(strict=True) != installer:
        raise ValueError("远程安装只接受宿主冻结的普通安装器")
    guest_request = {**request, "manifest": {**manifest, "installer": "setup.exe"}}
    validate_guest_request(guest_request)
    if installer_digest(installer) != manifest["installer_sha256"]:
        raise ValueError("宿主安装器与冻结摘要不一致")
    with open_resolved_file(lambda: ordinary_project_file(installer.parent, Path(installer.name))) as (_, source, info):
        size = info.st_size
        if not 0 < size <= _INSTALLER_LIMIT:
            raise ValueError("安装器超过远程传输大小上限")
        stream.write(_encoded({"request": guest_request, "installer_bytes": size}))
        if (_copy_exact(source, stream, size) != manifest["installer_sha256"] or source.read(1)):
            raise ValueError("生成传输帧时安装器字节发生变化")


def _read_response(stream, request, capture):
    record = _read_record(stream)
    measurement, guest, entries = (record.get(name) for name in ("measurement", "guest_id", "screenshots"))
    if (set(record) != {"identity", "guest_id", "measurement", "screenshots"}
            or record.get("identity") != request["identity"] or not isinstance(guest, str)
            or not _GUEST_ID.fullmatch(guest) or not installed_measurement_matches(measurement)
            or not isinstance(entries, list)
            or any(not isinstance(item, dict) or set(item) != {"path", "bytes"}
                   or type(item["bytes"]) is not int or not 0 < item["bytes"] <= _SCREENSHOT_LIMIT
                   for item in entries)
            or [item["path"] for item in entries] != _declared_screenshots(measurement)
            or sum(item["bytes"] for item in entries) > _RESULT_LIMIT):
        raise ValueError("远程安装测量与本轮请求或截图清单不一致")
    start = stream.tell()
    for item in entries:
        data = stream.read(item["bytes"])
        if (len(data) != item["bytes"] or not data.startswith(b"\x89PNG\r\n\x1a\n")
                or hashlib.sha256(data).hexdigest() != Path(item["path"]).stem):
            raise ValueError("远程截图被截断或摘要不一致")
    if stream.read(1):
        raise ValueError("远程安装控制回执含未声明的数据")
    stream.seek(start)
    captured = {item["path"]: capture(Path(item["path"]).name, stream.read(item["bytes"])) for item in entries}
    rows = [{**row, "screenshot": captured[row["screenshot"]]} if "screenshot" in row else row
            for row in measurement["assertions"]]
    return {"proof": {"request": request["identity"], "guest_id": guest, "platform": "win32", "destroyed": True},
            "measurement": {**measurement, "assertions": rows}}


def serve_case(reader, writer, launch, *, ready=None):
    """Run one controller request, then publish evidence after the guest is destroyed."""
    header = _read_record(reader)
    if header == {"probe": "sandbox-ready"}:
        if ready is None or reader.read(1):
            raise ValueError("远程安装预检请求无效")
        ready()
        writer.write(_encoded({"ready": True}))
        writer.flush()
        return
    size = header.get("installer_bytes")
    if set(header) != {"request", "installer_bytes"} or type(size) is not int or not 0 < size <= _INSTALLER_LIMIT:
        raise ValueError("远程安装请求的安装器长度无效")
    request = header["request"]
    _, filename, _, _, _ = validate_guest_request(request)
    with TemporaryDirectory(prefix="forchat-native-case-") as directory:
        root = Path(directory).resolve(strict=True)
        incoming = root / "input"
        incoming.mkdir()
        installer = incoming / filename
        with installer.open("xb") as stream:
            fingerprint = _copy_exact(reader, stream, size)
        if (reader.read(1) or fingerprint != request["identity"]["installer_sha256"]
                or installer_digest(installer) != fingerprint):
            raise ValueError("控制端收到的安装器并非冻结的安装件")
        request_path = incoming / "request.json"
        write_atomic_text(request_path, json.dumps(request, ensure_ascii=False, allow_nan=False))
        output = root / "result"
        guest = launch(request_path, output)
        if not isinstance(guest, str) or not _GUEST_ID.fullmatch(guest):
            raise ValueError("控制端未确认本次独立 Windows 来宾")
        result_path = ordinary_project_file(output, Path("measurement.json"))
        body = read_regular_file(result_path, _JSON_LIMIT) if result_path else None
        result = json.loads(body or b"null")
        if (not isinstance(result, dict) or set(result) != {"identity", "measurement"}
                or result["identity"] != request["identity"] or not installed_measurement_matches(result["measurement"])):
            raise ValueError("独立 Windows 测量与本轮请求不一致")
        entries = []
        total = 0
        for name in _declared_screenshots(result["measurement"]):
            data = read_installed_screenshot(output, name)
            if data is None:
                raise ValueError("独立 Windows 截图与测量记录不一致")
            total += len(data)
            if total > _RESULT_LIMIT:
                raise ValueError("独立 Windows 截图总大小超过上限")
            entries.append({"path": name, "bytes": len(data)})
        writer.write(_encoded({**result, "guest_id": guest, "screenshots": entries}))
        for entry in entries:
            data = read_installed_screenshot(output, entry["path"])
            if data is None or len(data) != entry["bytes"]:
                raise ValueError("发回独立 Windows 截图前文件发生变化")
            writer.write(data)
        writer.flush()


def windows_ssh_settings(config):
    fields = {"host", "port", "username", "identityFile", "knownHostsFile", "controllerPath"}
    if (not isinstance(config, dict) or set(config) - fields or not fields - {"port"} <= config.keys()):
        raise ValueError("Windows 安装控制端的 SSH 设置不完整")
    launcher = config["controllerPath"]
    if not isinstance(launcher, str) or not re.fullmatch(r"[a-zA-Z]:[\\/][a-zA-Z0-9 ._\\/()-]+", launcher):
        raise ValueError("Windows 安装控制程序须使用已准备好的本机绝对路径")
    path = PureWindowsPath(launcher)
    if (path.suffix.lower() not in {".cmd", ".exe"}
            or any(part == ".." or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                   for part in path.parts[1:])):
        raise ValueError("Windows 安装控制程序路径无效")
    if any(not isinstance(config[key], str) or not config[key].strip()
           for key in ("host", "username", "identityFile", "knownHostsFile")):
        raise ValueError("Windows 安装控制端的 SSH 设置格式无效")
    return {**config, "controllerPath": str(path)}


def _exchange(command, incoming, outgoing, timeout):
    timed_out = Event()
    with TemporaryFile() as errors:
        proc = processes.spawn(command, scrub=True, stdin=incoming, stdout=PIPE, stderr=errors,
                              text=False, encoding=None, errors=None)

        def interrupt():
            timed_out.set()
            with suppress(OSError):
                processes.kill_tree(proc)

        timer = Timer(timeout, interrupt)
        timer.daemon = True
        timer.start()
        try:
            received = 0
            with proc.stdout as reader:
                while data := reader.read(_BLOCK):
                    received += len(data)
                    if received > _RESULT_LIMIT + _JSON_LIMIT + 8:
                        raise ValueError("远程安装控制回执超过传输上限")
                    outgoing.write(data)
            proc.wait(timeout=10)
            if timed_out.is_set():
                raise ValueError("独立 Windows 安装验收超时")
            if proc.returncode:
                errors.seek(0)
                detail = redact_secrets(errors.read(2048).decode("utf-8", errors="replace").strip())
                raise ValueError(f"Windows 安装控制端未完成请求。{detail}")
        except TimeoutExpired:
            raise ValueError("独立 Windows 安装验收未正常结束") from None
        finally:
            timer.cancel()
            if proc.poll() is None:
                processes.kill_tree(proc)
                with suppress(TimeoutExpired):
                    proc.wait(timeout=5)
            processes.release(proc)


def exercise_over_ssh(settings, request, capture, *, timeout=900):
    """Invoke the fixed controller using the operator-pinned key and host identity."""
    target = windows_ssh_settings(settings)
    launcher = target["controllerPath"]
    command = [*pinned_ssh_argv(target), f'cmd.exe /d /s /c ""{launcher}""']
    with TemporaryFile() as incoming, TemporaryFile() as outgoing:
        incoming.write(_encoded({"probe": "sandbox-ready"}))
        incoming.seek(0)
        _exchange(command, incoming, outgoing, min(25, timeout))
        outgoing.seek(0)
        if _read_record(outgoing) != {"ready": True} or outgoing.read(1):
            raise ValueError("Windows 安装控制端未确认独立验收目标就绪")
    with TemporaryFile() as incoming, TemporaryFile() as outgoing:
        _write_request(incoming, request)
        incoming.seek(0)
        _exchange(command, incoming, outgoing, timeout)
        outgoing.seek(0)
        return _read_response(outgoing, request, capture)


def main(argv=None):
    if sys.stderr is not None and hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="运行已授权的独立 Windows 安装控制端")
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--wsb", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--desktop-queue", type=Path, help="SSH 与交互桌面任务共用的本机私有目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--desktop-task", help="预先登记的 Windows 交互桌面任务绝对名称")
    mode.add_argument("--desktop-once", action="store_true", help="在交互桌面接收一项已提交的安装验收")
    mode.add_argument("--print-desktop-task", action="store_true", help="仅输出按需任务定义")
    args = parser.parse_args(argv)
    desktop_mode = bool(args.desktop_task or args.desktop_once or args.print_desktop_task)
    if desktop_mode != (args.desktop_queue is not None):
        parser.error("桌面任务模式需要 --desktop-queue")

    from .installed_task_scheduler import require_interactive_process
    from .installed_windows_sandbox import check_windows_sandbox_ready, run_windows_sandbox

    def launch(request, output):
        require_interactive_process()
        return run_windows_sandbox(request, output, args.runtime, wsb=args.wsb, timeout=args.timeout)

    def ready():
        require_interactive_process()
        check_windows_sandbox_ready(args.runtime, args.wsb)

    try:
        if args.print_desktop_task:
            from .installed_task_scheduler import current_windows_sid, desktop_task_xml

            print(desktop_task_xml(args.runtime, args.desktop_queue, args.wsb, args.timeout, current_windows_sid()))
            return 0
        if args.desktop_once:
            from .installed_desktop import run_desktop_once

            run_desktop_once(args.desktop_queue, launch=launch, ready=ready)
            return 0
        if args.desktop_task:
            from .installed_desktop import DesktopSandboxBroker
            from .installed_task_scheduler import start_registered_desktop_task

            def start():
                return start_registered_desktop_task(
                    args.desktop_task, args.runtime, args.desktop_queue, args.wsb, args.timeout,
                )

            broker = DesktopSandboxBroker(args.desktop_queue, start, timeout=args.timeout)
            launch, ready = broker.launch, broker.ready
        serve_case(sys.stdin.buffer, sys.stdout.buffer, launch, ready=ready)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        print(redact_secrets(str(exc))[:1200], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
