"""Measure a frozen installer inside a controller-provisioned Windows guest."""
from __future__ import annotations

import argparse
from contextlib import suppress
import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path, PureWindowsPath
from sys import platform
from tempfile import TemporaryDirectory

from .atomic_file import (
    ordinary_project_directory,
    ordinary_project_file,
    read_regular_file,
    write_atomic_bytes,
    write_atomic_text,
)
from .installed_delivery import (
    exercise_installer,
    frozen_renderer_entry,
    installed_measurement_matches,
    installed_plan_digest,
    installed_startup_processes_match,
    installer_digest,
    isolated_assertions_match,
    isolated_case_identity,
    read_installed_screenshot,
    validate_installed_plan,
)
from .secrets_runtime import redact_secrets, secret_scope
from .subproc import SandboxUnavailable
from .workflow_package import SAFE_ID


_REQUEST_FIELDS = {"identity", "manifest", "plan", "exe", "database", "env"}
_MANIFEST_FIELDS = {"candidate", "source_commit", "installer", "installer_sha256", "payload"}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SHOT = re.compile(r"artifacts/[0-9a-f]{64}\.png")
_PNG = b"\x89PNG\r\n\x1a\n"
_REQUEST_LIMIT = 8 * 1024 * 1024
_SHOT_LIMIT = 32 * 1024 * 1024
_FAILURE_LIMIT = 8 * 1024
_FAILURE_TEXT_LIMIT = 1000
_GUEST_STAGES = {
    "request_validated": "来宾已核对本轮请求，尚未核对安装器摘要",
    "installer_verified": "来宾已核对安装器 SHA-256，尚未进入安装测量",
    "exercise_started": "来宾已进入安装测量，尚未返回测量结果",
}


def isolated_python_command(runtime, module, *arguments, windowless=False):
    """Use only the provisioned interpreter, code and packages in either Windows session."""
    paths = [str(runtime), str(runtime / "Lib/site-packages")]
    bootstrap = f"import sys,runpy;sys.path[:0]={paths!r};runpy.run_module({module!r},run_name='__main__')"
    interpreter = "pythonw.exe" if windowless else "python.exe"
    return [str(runtime / interpreter), "-I", "-B", "-c", bootstrap, *map(str, arguments)]


def _relative_file(value, *, basename=False):
    if not isinstance(value, str) or not value or re.search(r'[<>:"|?*\x00-\x1f]', value):
        raise ValueError("来宾安装路径必须是 Windows 普通相对文件路径")
    path = PureWindowsPath(value)
    if (path.anchor or not path.parts or basename and len(path.parts) != 1
            or path.as_posix() != value.replace("\\", "/")
            or any(part == ".." or part.endswith((".", " "))
                   or PureWindowsPath(part).is_reserved() for part in path.parts)):
        raise ValueError("来宾安装路径必须是 Windows 规范相对文件路径")
    return path.as_posix()


def _plain_directory(path):
    anchor = Path(path.anchor)
    if anchor.drive.startswith("\\") or ordinary_project_directory(anchor, path.relative_to(anchor)) is None:
        raise ValueError("来宾数据目录必须是普通目录，且不能经过链接")
    return path


def _overlaps(first, second):
    return first.is_relative_to(second) or second.is_relative_to(first)


def _unique_members(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("来宾请求中的 JSON 字段重复")
    return result


def _invalid_constant(_):
    raise ValueError("来宾请求中的 JSON 数值必须是有限值")


def _finite_number(raw):
    value = float(raw)
    if not math.isfinite(value):
        _invalid_constant(raw)
    return value


def _request_file(path):
    if path.suffix.lower() != ".json" or ordinary_project_file(path.parent, Path(path.name)) is None:
        raise ValueError("来宾请求文件必须是普通 JSON 文件")
    data = read_regular_file(path, _REQUEST_LIMIT)
    if not data:
        raise ValueError("来宾请求文件为空、不可读或超过大小限制")
    request = json.loads(data, object_pairs_hook=_unique_members, parse_float=_finite_number,
                         parse_constant=_invalid_constant)
    return request


def _validated_manifest(request):
    identity, manifest = request["identity"], request["manifest"]
    if (not isinstance(identity, dict) or not isinstance(manifest, dict)
            or not _MANIFEST_FIELDS <= manifest.keys() or "payload_root" in manifest
            or not isinstance(manifest["candidate"], str) or not manifest["candidate"]
            or not isinstance(manifest["installer_sha256"], str)
            or not _SHA256.fullmatch(manifest["installer_sha256"])):
        raise ValueError("来宾请求缺少冻结的候选和安装器")
    executor, run_id, request_id = (identity.get(key) for key in ("executor_id", "run_id", "request_id"))
    if (not all(isinstance(value, str) and SAFE_ID.fullmatch(value) for value in (executor, run_id))
            or not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id)
            or identity != isolated_case_identity(executor, run_id, request_id, manifest,
                                                  installed_plan_digest(request["plan"]))):
        raise ValueError("来宾请求身份与提交、候选、安装器或用例计划不一致")
    package = _relative_file(manifest["installer"], basename=True)
    exe = _relative_file(request["exe"])
    database = _relative_file(request["database"])
    payload = manifest["payload"]
    if (not isinstance(payload, dict) or not payload
            or any(_relative_file(name) != name or not isinstance(digest, str)
                   or not _SHA256.fullmatch(digest) for name, digest in payload.items())):
        raise ValueError("来宾安装载荷须绑定普通文件路径和 SHA-256")
    normalized = {PureWindowsPath(name) for name in payload}
    if (len(normalized) != len(payload)
            or any(parent in normalized for name in normalized for parent in name.parents)):
        raise ValueError("来宾安装载荷存在重复、别名或文件与目录冲突")
    if (Path(package).suffix.lower() != ".exe" or PureWindowsPath(exe).suffix.lower() != ".exe"
            or exe not in payload or (frozen_renderer_entry(manifest) or "resources/app.asar") not in payload):
        raise ValueError("来宾请求缺少 EXE 安装器、应用入口或冻结渲染文件")
    return package, exe, database


def _validated_environment(env):
    if (not isinstance(env, dict) or any(not key or any(char in key for char in "=\0")
                                       or not isinstance(value, str) or "\0" in value
                                       for key, value in env.items())
            or len({key.casefold() for key in env}) != len(env)):
        raise ValueError("来宾应用环境变量格式无效")
    return env


def validate_guest_request(request):
    if not isinstance(request, dict) or set(request) != _REQUEST_FIELDS:
        raise ValueError("来宾请求字段无效")
    _, _, formal = validate_installed_plan(request["plan"], isolated=True)
    package, exe, database = _validated_manifest(request)
    return formal, package, exe, database, _validated_environment(request["env"])


def _capture(root, data):
    if not isinstance(data, bytes) or not data.startswith(_PNG) or len(data) > _SHOT_LIMIT:
        raise ValueError("来宾截图须为大小受限的 PNG")
    target = Path("artifacts") / (hashlib.sha256(data).hexdigest() + ".png")
    _plain_directory((root / target).parent)
    write_atomic_bytes(root / target, data)
    return target.as_posix()


def _published_shots(work, output, assertions):
    shots = {row["screenshot"] for row in assertions if "screenshot" in row
             and isinstance(row["screenshot"], str)}
    if any("screenshot" in row and (not isinstance(row["screenshot"], str)
                                   or not _SHOT.fullmatch(row["screenshot"])) for row in assertions):
        raise ValueError("来宾测量中的截图路径无效")
    if shots:
        (output / "artifacts").mkdir()
    for name in sorted(shots):
        relative = Path(name)
        data = read_installed_screenshot(work, name)
        if not data:
            raise ValueError("来宾截图与测量中的 SHA-256 不一致")
        write_atomic_bytes(output / relative, data)


def guest_failure_path(output: Path) -> Path:
    return output.with_name(output.name + ".failure.json")


def _failure_text(error):
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", redact_secrets(error)).split())[:_FAILURE_TEXT_LIMIT]


def _write_guest_diagnostic(output, identity, **details):
    path = guest_failure_path(output)
    _plain_directory(path.parent)
    prior = _read_guest_diagnostic(output, identity)
    if prior is not None and "error" in prior:
        raise ValueError("来宾失败回执已存在")
    data = json.dumps({"identity": identity, **details}, ensure_ascii=False).encode("utf-8")
    if len(data) <= _FAILURE_LIMIT:
        write_atomic_bytes(path, data)


def _write_guest_failure(output, request, exc):
    with secret_scope(request["env"]):
        cause = _failure_text(f"{type(exc).__name__}: {exc}")
    _write_guest_diagnostic(output, request["identity"], error=cause)


def _write_guest_stage(output, request, stage):
    with suppress(OSError, RuntimeError, ValueError):
        _write_guest_diagnostic(output, request["identity"], stage=stage)


def _read_guest_diagnostic(output: Path, identity):
    if identity is None:
        return None
    path = guest_failure_path(output)
    if not os.path.lexists(path):
        return None
    try:
        plain = ordinary_project_file(path.parent, Path(path.name))
        data = read_regular_file(plain, _FAILURE_LIMIT) if plain else None
        record = json.loads(data or b"null", object_pairs_hook=_unique_members, parse_constant=_invalid_constant)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise SandboxUnavailable("Windows Sandbox 来宾失败回执不可读") from exc
    if not isinstance(record, dict) or set(record) not in ({"identity", "error"}, {"identity", "stage"}):
        raise SandboxUnavailable("Windows Sandbox 来宾失败回执格式无效")
    if record["identity"] != identity:
        raise SandboxUnavailable("Windows Sandbox 来宾失败回执与本轮请求不一致")
    return record


def guest_diagnostic_stage(output: Path, identity):
    """Read the last reported stage or reject a terminal guest error."""
    record = _read_guest_diagnostic(output, identity)
    if record is None:
        return None
    if "stage" in record:
        stage = record["stage"]
        if not isinstance(stage, str) or stage not in _GUEST_STAGES:
            raise SandboxUnavailable("Windows Sandbox 来宾诊断阶段无效")
        return stage
    cause = record["error"]
    if not isinstance(cause, str) or len(cause) > _FAILURE_TEXT_LIMIT or not (cause := _failure_text(cause)):
        raise SandboxUnavailable("Windows Sandbox 来宾失败回执的错误内容无效")
    raise SandboxUnavailable("Windows Sandbox 来宾安装测量失败：" + cause)


def guest_timeout_detail(stage, identity):
    if identity is None:
        return ""
    detail = _GUEST_STAGES.get(stage)
    return "。最后核对的阶段是" + detail if detail else "。未收到可核对的来宾阶段"


def _measure(source, output, request, formal, package, exe, database, env):
    installer = ordinary_project_file(source, Path(package))
    expected = request["identity"]["installer_sha256"]
    if installer is None or installer_digest(installer) != expected:
        raise ValueError("来宾收到的安装器与冻结的 SHA-256 不一致")
    _write_guest_stage(output, request, "installer_verified")
    manifest = {**request["manifest"], "installer": str(installer)}

    with TemporaryDirectory(prefix="forchat-installed-guest-") as directory:
        work = Path(directory).resolve(strict=True)
        if _overlaps(work, source) or _overlaps(work, output):
            raise ValueError("来宾安装和 profile 须位于本机临时目录")
        (work / "artifacts").mkdir()
        _write_guest_stage(output, request, "exercise_started")
        measurement = exercise_installer(
            manifest, work / "execution", exe, database, env, request["plan"],
            lambda _name, data: _capture(work, data),
        )
        if not installed_measurement_matches(measurement):
            raise ValueError("来宾安装执行未返回完整的测量")
        if measurement["ok"] and formal and (
            not installed_startup_processes_match(measurement, manifest, exe)
            or not isolated_assertions_match(work, measurement["assertions"], request["plan"])
        ):
            raise ValueError("来宾测量缺少当前安装进程与完整正式断言")
        if ordinary_project_file(source, Path(package)) != installer or installer_digest(installer) != expected:
            raise ValueError("测量期间来宾安装器字节发生变化")
        result = {"identity": request["identity"], "measurement": measurement}
        body = json.dumps(result, ensure_ascii=False, allow_nan=False)
        _plain_directory(output.parent)
        output.mkdir()
        _published_shots(work, output, measurement["assertions"])
        write_atomic_text(output / "measurement.json", body)
    return result


def measure(request_path: Path, output: Path) -> dict:
    """Run one guest request and write measurements for the controller to verify."""
    if platform != "win32":
        raise ValueError("安装测量只能在 Windows 来宾中执行")
    request_path, output = request_path.absolute(), output.absolute()
    source = _plain_directory(request_path.parent)
    _plain_directory(output.parent)
    _relative_file(output.name, basename=True)
    if (_overlaps(source, output) or _overlaps(source, guest_failure_path(output))
            or os.path.lexists(output) or os.path.lexists(guest_failure_path(output))):
        raise ValueError("测量输出必须与输入分离，并使用尚未创建的目录")
    request = _request_file(request_path)
    parameters = validate_guest_request(request)
    _write_guest_stage(output, request, "request_validated")
    try:
        return _measure(source, output, request, *parameters)
    except Exception as exc:
        with suppress(OSError, RuntimeError, ValueError):
            _write_guest_failure(output, request, exc)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="在 Windows 来宾中测量已冻结的安装用例")
    parser.add_argument("request", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        measure(args.request, args.output)
    except Exception as exc:
        print(redact_secrets(str(exc))[:1200], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
