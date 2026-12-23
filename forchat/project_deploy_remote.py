"""Fixed remote program for OpenSSH static-site deployments.

The target needs Python 3, without a ForChat installation. No user-supplied
commands or project code run on the server.
"""

REMOTE_PROGRAM = r"""
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import sys
import tempfile
import platform
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zipfile import ZipFile

ARCHIVE_LIMIT = 64 * 1024 ** 2
PACKAGE_LIMIT = 128 * 1024 ** 2
FILE_LIMIT = 4096
REF = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")
PREFIX = "FORCHAT_DEPLOYMENT "

def plain(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("部署目录不能通过链接引用。")
    return path

def write_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".record-", delete=False) as output:
        temporary = Path(output.name)
        json.dump(value, output, ensure_ascii=True)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)

def read_json(path, default=None):
    try:
        return json.loads(plain(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default

def sha_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()

def safe_entry(name):
    path = PurePosixPath(name)
    return (name == path.as_posix() and bool(path.parts) and not path.is_absolute()
            and not any(part.startswith(".") or ":" in part or "\\" in part
                        or any(ord(char) < 32 for char in part) for part in path.parts))

def site_digest(tree):
    records = {}
    size = 0
    for path in plain(tree).rglob("*"):
        plain(path)
        if path.is_dir():
            continue
        relative = path.relative_to(tree).as_posix()
        if not path.is_file() or not safe_entry(relative) or len(records) >= FILE_LIMIT:
            raise ValueError("服务器上的版本目录已变化。")
        size += path.stat().st_size
        if size > PACKAGE_LIMIT:
            raise ValueError("服务器上的版本目录已变化。")
        records[relative] = sha_file(path)
    return hashlib.sha256(json.dumps(records, sort_keys=True).encode("utf-8")).hexdigest()

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None

def probe(url, digest, phase):
    result = {"phase": phase, "status": None, "ok": False}
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        request = Request(url, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
        with opener.open(request, timeout=5) as response:
            body = response.read(8 * 1024 ** 2 + 1)
            result["status"] = response.status
            result["ok"] = (response.status == 200 and len(body) <= 8 * 1024 ** 2
                            and hashlib.sha256(body).hexdigest() == digest)
    except HTTPError as exc:
        result["status"] = exc.code
        exc.close()
    except (URLError, OSError, ValueError):
        pass
    return result

class Releases:
    def __init__(self, root, *, readonly=False):
        self.root = plain(Path(root))
        if not self.root.is_absolute() or not self.root.is_dir() or self.root == self.root.parent:
            raise ValueError("服务器上没有这个部署目录。")
        self.control = plain(self.root / ".forchat")
        self.releases = plain(self.control / "releases")
        self.records = plain(self.control / "records")
        if not readonly:
            for folder in (self.control, self.releases, self.records):
                folder.mkdir(exist_ok=True)

    def inspect(self, args):
        owner = read_json(self.control / "owner.json")
        active = self.active()
        if owner != args["projectId"] and (owner is not None or active is not None):
            raise ValueError("部署目录已被另一个项目使用。")
        current = self.receipt(active)
        if not os.access(self.control if self.control.exists() else self.root, os.W_OK):
            raise ValueError("当前账号无权写入部署目录。")
        checks = [probe(args["healthUrl"], current["entrySha256"], "publish")] if current else []
        history = read_json(self.control / "active.json", {})
        previous = self.receipt(history.get("previous")) if history.get("current") == active else None
        return {"status":"connected", "system":platform.system(), "hostname":platform.node(),
                "current":current, "previous":previous, "checks":checks}

    def active(self):
        link = self.root / "current"
        if not link.is_symlink():
            if link.exists():
                raise ValueError("服务器已有非 ForChat 管理的 current 目录。")
            return None
        target = link.readlink()
        if target.parent.as_posix() != ".forchat/releases" or not REF.fullmatch(target.name):
            raise ValueError("服务器的 current 指向其他位置。")
        return target.name

    def receipt(self, version_id):
        if version_id is None:
            return None
        if not isinstance(version_id, str) or not REF.fullmatch(version_id):
            raise ValueError("服务器版本记录无效。")
        value = read_json(self.records / (version_id + ".json"))
        if not isinstance(value, dict) or value.get("versionId") != version_id:
            raise ValueError("服务器版本记录缺失。")
        return value

    def point(self, version_id):
        current = self.root / "current"
        if version_id is None:
            current.unlink(missing_ok=True)
            return
        with tempfile.TemporaryDirectory(prefix=".pointer-", dir=self.control) as directory:
            link = Path(directory) / "site"
            link.symlink_to(PurePosixPath(".forchat", "releases", version_id), target_is_directory=True)
            link.replace(current)

    def store(self, release, bundle_sha):
        version_id = release["versionId"]
        target = plain(self.releases / version_id)
        with tempfile.TemporaryDirectory(prefix=".upload-", dir=self.control) as directory:
            stage = Path(directory)
            archive = stage / "site.zip"
            with archive.open("wb") as destination:
                data = sys.stdin.buffer.read(ARCHIVE_LIMIT + 1)
                if not data or len(data) > ARCHIVE_LIMIT or hashlib.sha256(data).hexdigest() != bundle_sha:
                    raise ValueError("上传内容与待部署包校验值不一致。")
                destination.write(data)
            bundle = stage / "site"
            bundle.mkdir()
            with ZipFile(archive) as package:
                parts = package.infolist()
                if len(parts) > FILE_LIMIT or sum(item.file_size for item in parts) > PACKAGE_LIMIT:
                    raise ValueError("待部署包超出服务器限制。")
                for item in parts:
                    if not safe_entry(item.filename) or item.is_dir():
                        raise ValueError("待部署包中的文件路径无效。")
                    destination = bundle / item.filename
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with package.open(item) as source, destination.open("xb") as output:
                        shutil.copyfileobj(source, output, length=65536)
            if sha_file(bundle / "index.html") != release["entrySha256"]:
                raise ValueError("部署包的首页校验失败。")
            complete = dict(release, siteSha256=site_digest(bundle))
            existing = read_json(self.records / (version_id + ".json"))
            if target.exists():
                if site_digest(target) != complete["siteSha256"] or (existing is not None and existing != complete):
                    raise ValueError("服务器上存在不同内容的同编号版本。")
            else:
                bundle.replace(target)
            write_json(self.records / (version_id + ".json"), complete)
        return complete

    def apply(self, args):
        marker = self.control / "owner.json"
        owner = read_json(marker)
        if owner is None:
            if self.active() is not None:
                raise ValueError("部署目录已被另一个项目使用。")
            write_json(marker, args["projectId"])
        elif owner != args["projectId"]:
            raise ValueError("部署目录已被另一个项目使用。")

        state_file = self.control / "active.json"
        pending_file = self.control / "pending.json"
        state = read_json(state_file, {"current": None, "previous": None})
        if pending := read_json(pending_file):
            active = self.active()
            if active == pending["to"] and state["current"] == pending["from"]:
                self.point(pending["from"])
            pending_file.unlink()
        before = self.active()
        current = self.receipt(before)
        previous = self.receipt(state["previous"])
        result = {"current": current, "previous": previous, "checks": []}
        if before != state["current"] or before != args["expectedVersionId"]:
            return dict(result, status="failed", error="服务器上的当前版本与本地记录不同，请查看部署记录后重试。")

        version_id = args["versionId"]
        if not REF.fullmatch(version_id):
            raise ValueError("部署版本 ID 无效。")
        if args["action"] == "publish":
            candidate = self.store(args["release"], args["archiveSha256"])
        else:
            if version_id != state["previous"]:
                raise ValueError("服务器的回滚点与本地记录不同。")
            candidate = self.receipt(version_id)
            if candidate["siteSha256"] != site_digest(self.releases / version_id):
                raise ValueError("服务器回滚版本的文件已变化。")

        result["checks"].append({"phase": "package", "status": None, "ok": True})
        switched = before != version_id
        if switched:
            write_json(pending_file, {"from": before, "to": version_id})
        succeeded = False
        try:
            if switched:
                self.point(version_id)
            check = probe(args["healthUrl"], candidate["entrySha256"], args["action"])
            result["checks"].append(check)
            if check["ok"]:
                if switched:
                    write_json(state_file, {"current": version_id, "previous": before})
                succeeded = True
        finally:
            if switched and not succeeded and self.active() == version_id:
                self.point(before)
            if switched:
                pending_file.unlink(missing_ok=True)
        if succeeded:
            status = "published" if args["action"] == "publish" else "rolled_back"
            return dict(result, status=status, current=candidate, previous=current if switched else previous)
        if current:
            restore = probe(args["healthUrl"], current["entrySha256"], "restore")
            result["checks"].append(restore)
            if restore["ok"] and switched and args["action"] == "publish":
                return dict(result, status="rolled_back", error="新版本上线检查失败，已恢复并验证上一个版本。")
            if not restore["ok"]:
                return dict(result, status="failed", error="上线检查失败，原版本也未通过复检。")
        return dict(result, status="failed", error="上线检查未通过，已恢复原部署状态。")

def main():
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    os.umask(0o022)
    data = json.loads(sys.argv[1])
    try:
        sites = Releases(data["remoteDirectory"], readonly=data["action"] == "probe")
        if data["action"] == "probe":
            result = sites.inspect(data)
        elif data["action"] in ("publish", "rollback"):
            with sqlite3.connect(plain(sites.control / "lock.sqlite"), timeout=10) as lock:
                lock.execute("BEGIN IMMEDIATE")
                result = sites.apply(data)
        else:
            raise ValueError("未知部署操作。")
    except ValueError as exc:
        result = {"status": "failed", "error": str(exc), "checks": []}
    except (OSError, RuntimeError, sqlite3.Error):
        result = {"status": "failed", "error": "服务器无法写入或校验部署文件。", "checks": []}
    print(PREFIX + json.dumps(result, ensure_ascii=True), flush=True)

main()
"""
