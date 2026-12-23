"""Verify accepted releases and open host-key-pinned OpenSSH connections."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shlex
import shutil
import stat
from pathlib import Path, PurePosixPath
from subprocess import DEVNULL, TimeoutExpired
from tempfile import TemporaryFile
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from . import exec as processes
from . import lan_network
from .atomic_file import ordinary_project_file
from .input_snapshot import freeze_input_tree
from .project_deploy_remote import REMOTE_PROGRAM
from .project_input import excluded_input_name, is_build_output_name
from .project_versions import accepted_artifact

LOCAL_KEYS = {"identityFile", "knownHostsFile"}
_SSH_KEYS = {"host", "port", "username"} | LOCAL_KEYS
_WEB_KEYS = {"remoteDirectory", "siteDirectory", "healthUrl"}
_APP_KEYS = {"kind", "receiverId", "archivePath"}
VERSION_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_HOST = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}\Z")
_USER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}\Z")
_SSH_USER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_. -]{0,63}\Z")
_FILE_TYPES = set("html htm css js mjs json txt xml csv webmanifest wasm map png jpg jpeg gif svg "
                  "webp avif ico bmp woff woff2 ttf otf pdf mp4 webm mp3 ogg wav".split())
_HOST_VALUE = "请填写有效的服务器地址和 SSH 账号。"
_BUNDLE_LIMIT = 64 * 1024 ** 2
MAX_ARCHIVE = 512 * 1024 ** 2
_SITE_LIMIT = 128 * 1024 ** 2
_FILE_LIMIT = 4096
_REMOTE_ARG = "import base64;exec(base64.b64decode(" + repr(base64.b64encode(REMOTE_PROGRAM.encode()).decode()) + "))"
_RECORD_PREFIX = "FORCHAT_DEPLOYMENT "


def _field(value: dict, name: str, maximum: int = 1024) -> str:
    text = value.get(name)
    if not isinstance(text, str) or not text.strip() or len(text) > maximum or any(ord(c) < 32 for c in text):
        raise ValueError("目标服务器设置不完整或格式无效。")
    return text.strip()


def _public_path(name: str, *, allow_build_output: bool = False) -> bool:
    path = PurePosixPath(name)
    return (name == path.as_posix() and bool(path.parts) and not path.is_absolute()
            and not any(part.startswith(".") or ":" in part or "\\" in part
                        or (excluded_input_name(part) and not (allow_build_output and is_build_output_name(part)))
                        or any(ord(char) < 32 for char in part) for part in path.parts))


def _key_file(name: str) -> str:
    path = Path(name).expanduser()
    try:
        if (path.is_absolute() and not path.drive.startswith("\\\\") and path.resolve(strict=True) == path
                and not any(c in str(path) for c in '\"%\n\r')
                and stat.S_ISREG(path.lstat().st_mode) and path.stat().st_size > 0):
            return str(path)
    except (OSError, RuntimeError, ValueError):
        pass
    raise ValueError("请选择已存在的本机 SSH 私钥文件和 known_hosts 文件。")


def valid_host(host):
    return isinstance(host, str) and bool(_HOST.fullmatch(host))


def _ssh_address(raw: dict, user_pattern: re.Pattern) -> tuple[str, int, str]:
    host, username = _field(raw, "host", 253), _field(raw, "username", 64)
    port = raw.get("port", 22)
    if not valid_host(host) or not user_pattern.fullmatch(username) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(_HOST_VALUE)
    return host, port, username


def _archive_path(raw: dict) -> str:
    archive = raw.get("archivePath", "")
    if (not isinstance(archive, str) or len(archive) > 512
            or archive and (not archive.lower().endswith(".zip") or not _public_path(archive, allow_build_output=True))):
        raise ValueError("应用路径应指向已验收版本内的 ZIP 文件。")
    return archive


def target_settings(raw: dict) -> dict:
    app = raw.get("kind") == "application"
    if app and raw.get("transport") == "lan":
        if set(raw) - {"kind", "transport", "host", "port", "archivePath", "interface"}:
            raise ValueError("局域网连接设置包含未知字段。")
        interface = lan_network.route(raw.get("host"), raw.get("port"), raw.get("interface"))
        return {**raw, "interface": interface.address, "archivePath": _archive_path(raw)}
    if set(raw) - _SSH_KEYS - (_APP_KEYS if app else _WEB_KEYS):
        raise ValueError("目标服务器设置包含未知字段。")
    host, port, username = _ssh_address(raw, _SSH_USER if app else _USER)
    login = {"host": host, "port": port, "username": username,
             "identityFile": _key_file(_field(raw, "identityFile")),
             "knownHostsFile": _key_file(_field(raw, "knownHostsFile"))}
    if app:
        archive = _archive_path(raw)
        identity = _field(raw, "receiverId", 32)
        if not re.fullmatch("[a-f0-9]{32}", identity):
            raise ValueError("接收端编号无效。")
        return {**login, "kind": "application", "archivePath": archive, "receiverId": identity}
    remote = _field(raw, "remoteDirectory")
    folder = PurePosixPath(remote)
    if (not folder.is_absolute() or folder == folder.parent or folder.as_posix() != remote
            or remote.startswith("//") or any(part in (".", "..", ".forchat") for part in folder.parts)
            or "\\" in remote or ":" in remote):
        raise ValueError("请填写 Linux 服务器上已准备好的绝对部署目录。")
    site = _field({"siteDirectory": raw.get("siteDirectory", ".")}, "siteDirectory", 240)
    if site != "." and not _public_path(site, allow_build_output=True):
        raise ValueError("静态站点目录必须是验收版本中的普通相对目录。")
    health = _field(raw, "healthUrl", 2048)
    try:
        url = urlsplit(health)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.password is not None or url.fragment or url.query or url.port == 0):
            raise ValueError
    except ValueError:
        raise ValueError("健康检查必须填写可访问首页的 HTTP 或 HTTPS 地址。") from None
    return {**login, "remoteDirectory": remote, "siteDirectory": site,
            "healthUrl": url._replace(path=url.path or "/").geturl()}


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def release_bundle(snapshot: Path, record: dict, target: dict, staging: Path,
                   artifact_index=None) -> tuple[Path, str, str | None]:
    if artifact_index is not None:
        delivered = accepted_artifact(snapshot.parent.parent, record, artifact_index)
        if (not delivered or record.get("run_id") != snapshot.name or delivered[0]["type"] != "archive"
                or delivered[1].suffix.lower() != ".zip" or not 0 < delivered[1].stat().st_size <= MAX_ARCHIVE):
            raise ValueError("该版本未登记此 ZIP 交付文件，或文件超过 512 MiB。")
        package = staging / "delivery.zip"
        shutil.copyfile(delivered[1], package)
        digest = file_digest(package)
        if digest != delivered[0]["sha256"]:
            raise ValueError("已归档 ZIP 与验收摘要不一致。")
        return package, digest, None
    frozen = staging / "snapshot"
    freeze_input_tree(snapshot, frozen, expected=record["accepted_sha256"])
    if target.get("kind") == "application":
        try:
            package = ordinary_project_file(frozen, Path(target["archivePath"]))
        except FileNotFoundError:
            package = None
        if not package or package.suffix.lower() != ".zip" or not 0 < package.stat().st_size <= MAX_ARCHIVE:
            raise ValueError("已验收版本缺少指定的 ZIP 文件，或文件超过 512 MiB。")
        return package, file_digest(package), None
    site = frozen / target["siteDirectory"]
    entry = site / "index.html"
    if not site.is_dir() or not entry.is_file() or not 0 < entry.stat().st_size <= 8 * 1024 ** 2:
        raise ValueError("验收版本中的静态目录缺少有效的 index.html。")
    names = []
    size = 0
    for path in site.rglob("*"):
        relative = path.relative_to(site).as_posix()
        if path.is_dir():
            if not _public_path(relative):
                raise ValueError("静态目录包含不应发布的目录。")
            continue
        suffix = path.suffix.removeprefix(".").casefold()
        if suffix not in _FILE_TYPES or not _public_path(relative):
            raise ValueError("静态目录包含不应发布的文件，请选择专用的公开产物目录。")
        size += path.stat().st_size
        names.append((relative, path))
        if len(names) > _FILE_LIMIT or size > _SITE_LIMIT:
            raise ValueError("静态产物超过发布限制（4096 文件或 128 MiB）。")
    bundle = staging / "site.zip"
    with ZipFile(bundle, "w", compression=ZIP_DEFLATED, compresslevel=3, strict_timestamps=False) as archive:
        for relative, path in sorted(names):
            archive.write(path, relative)
    if bundle.stat().st_size > _BUNDLE_LIMIT:
        raise ValueError("压缩后的部署包超过 64 MiB。")
    return bundle, file_digest(bundle), file_digest(entry)


def pinned_ssh_argv(target: dict, *, forward_port: int | None = None) -> list[str]:
    """Build an argv for an unattended, host-key-pinned OpenSSH connection."""
    host, port, username = _ssh_address(target, _SSH_USER)
    ssh = shutil.which("ssh")
    if not ssh:
        raise ValueError("本机没有 OpenSSH 客户端。")
    identity = _key_file(_field(target, "identityFile"))
    known_hosts = Path(_key_file(_field(target, "knownHostsFile"))).as_posix()
    if forward_port is not None and (type(forward_port) is not int or not 1024 <= forward_port <= 65535):
        raise ValueError("接收端端口无效。")
    return [
        ssh, "-F", "none", "-T", "-p", str(port), "-i", identity,
        "-o", f'UserKnownHostsFile="{known_hosts}"', "-o", "GlobalKnownHostsFile=none",
        "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ForwardAgent=no",
        "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=10",
        *(["-W", f"127.0.0.1:{forward_port}"] if forward_port is not None else []),
        "-l", username, host,
    ]


def ssh_command(target: dict, arguments: dict) -> list[str]:
    script = "python3 -c " + shlex.quote(_REMOTE_ARG) + " " + shlex.quote(json.dumps(arguments, ensure_ascii=True))
    return [*pinned_ssh_argv(target), script]


def ssh_problem(diagnostics):
    """Translate known SSH errors without echoing keys, account names or remote output."""
    diagnostics.seek(0)
    message = diagnostics.read(8192).lower()
    for fragment, explanation in (
        (b"bad permissions", "本机 SSH 私钥文件权限过宽，OpenSSH 拒绝使用。"),
        (b"unprotected private key", "本机 SSH 私钥文件权限过宽，OpenSSH 拒绝使用。"),
        (b"host key verification failed", "主机密钥未登记或已变化，请先核对 known_hosts。"),
        (b"permission denied", "SSH 登录失败，请检查账号、公钥授权和私钥可用性。"),
        (b"administratively prohibited", "对方 SSH 服务不允许转发到 ForChat 接收端。"),
        (b"open failed", "SSH 已连接，无法访问接收端。请核对对方是否仍在接收及授权码。"),
        (b"connection refused", "SSH 端口拒绝连接，请核对地址、端口和 SSH 服务状态。"),
        (b"could not resolve", "无法解析目标主机名。"),
        (b"timed out", "SSH 连接超时，请检查目标电脑是否在线。"),
    ):
        if fragment in message:
            return explanation
    return None


def transfer(target: dict, arguments: dict, package: Path | None = None) -> dict:
    command = ssh_command(target, arguments)
    with TemporaryFile() as output, TemporaryFile() as diagnostics:
        stdin = package.open("rb") if package else None
        try:
            process = processes.spawn(command, scrub=True, stdin=stdin or DEVNULL, stderr=diagnostics, stdout=output)
            try:
                process.wait(timeout=22 if arguments.get("action") == "probe" else 180)
            except TimeoutExpired:
                processes.kill_tree(process)
                process.wait()
                raise ValueError("服务器连接或部署超时。当前上线状态还需核对。") from None
            finally:
                processes.release(process)
        finally:
            if stdin is not None:
                stdin.close()
        if process.returncode:
            raise ValueError(ssh_problem(diagnostics) or "OpenSSH 连接或远程执行失败，请检查主机密钥、账号授权和 Python 3。")
        output.seek(0)
        data = output.read(64 * 1024 + 1).decode("utf-8", errors="replace")
    records = [line[len(_RECORD_PREFIX):] for line in data.splitlines() if line.startswith(_RECORD_PREFIX)]
    if len(data) > 64 * 1024 or len(records) != 1:
        raise ValueError("无法读取服务器的部署回执。当前上线状态还需核对。")
    value = json.loads(records[0])
    if not isinstance(value, dict):
        raise ValueError("服务器返回了无效的部署回执。")
    return value
