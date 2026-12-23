"""Run-scoped installed-candidate evidence shared by reviewer, owner and coordinator."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from sys import platform
from tempfile import NamedTemporaryFile

from .atomic_file import (
    open_resolved_file,
    ordinary_project_directory,
    ordinary_project_file,
    read_regular_file,
)
from .check_specs import relative_check_path
from .input_snapshot import tree_manifest
from .installed_checks import (
    canonical_installed_plan,
    exercise,
    historical_installed_plan_matches,
    installed_plan_digest,
    installed_renderer_url,
    steps_for_visit,
    validate_installed_plan,
)
from .installed_database import fresh_database_assertion, fresh_database_plan
from .isolation import ProjectIsolation, bound_workspace, current
from .package_binary import pe_header_offset, verify_portable_zip
from .receipt_images import publish_receipt_image
from .subproc import SandboxUnavailable, run


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def installer_digest(path: Path) -> str:
    """Check the Windows executable format and hash the same open file."""
    error = "安装验收需要 Windows PE .exe 安装器，便携 ZIP 或普通文件不能用于试装"
    if path.suffix.lower() != ".exe":
        raise ValueError(error)
    with path.open("rb") as stream:
        pe_header_offset(stream, error)
        stream.seek(0)
        return hashlib.file_digest(stream, "sha256").hexdigest()


def publish_verified_installer(stage, source, sha256, checkout, output):
    """Atomically copy the verified installer bytes to the bound destination."""
    relative = Path(output)
    target = checkout / relative
    if target.resolve() != target or not target.parent.is_dir():
        raise ValueError("安装器目标目录未就绪或经过链接")
    if (ordinary_project_directory(checkout, relative.parent) is None
            or (target.exists() and ordinary_project_file(checkout, relative) is None)):
        raise ValueError("安装器目标不是绑定目录内的普通文件")
    prepared = None
    try:
        # Create the temporary sibling where it inherits the destination ACL.
        with open_resolved_file(lambda: ordinary_project_file(stage, source.relative_to(stage))) as (_, stream, _):
            with NamedTemporaryFile(mode="wb", prefix=".forchat-package-", suffix=".tmp",
                                    dir=target.parent, delete=False) as writer:
                prepared = Path(writer.name)
                shutil.copyfileobj(stream, writer, length=1024**2)
        if digest(prepared) != sha256 or target.resolve() != target:
            raise ValueError("安装器在落盘前发生变化")
        prepared.replace(target)
    finally:
        if prepared is not None:
            prepared.unlink(missing_ok=True)


def frozen_renderer_entry(manifest: dict) -> str | None:
    """Bind an unpacked renderer to a file in the trusted adapter's payload."""
    if "renderer_entry" not in manifest:
        return None
    entry = manifest["renderer_entry"]
    if (not relative_check_path(entry) or not entry.startswith("resources/app/")
            or PurePosixPath(entry).as_posix() != entry or PurePosixPath(entry).suffix.lower() != ".html"
            or re.search(r'[<>:"\\|?*\x00-\x1f]', entry)
            or any(part.endswith((" ", ".")) for part in entry.split("/"))):
        raise ValueError("renderer_entry 必须是 resources/app/ 内的相对 HTML 文件路径")
    payload = manifest.get("payload")
    expected = payload.get(entry) if isinstance(payload, dict) else None
    if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("renderer_entry 缺少冻结的安装文件 SHA-256")
    return entry


def freeze_installed_payload(manifest: dict, exe: str) -> dict:
    """Capture a trusted adapter's complete electron-builder staging payload."""
    if "payload_root" not in manifest:
        return manifest
    result = dict(manifest)
    staging = Path(result.pop("payload_root")).absolute()
    if staging.resolve(strict=True) != staging:
        raise ValueError("安装载荷目录不能经过链接")
    payload = {path: fingerprint for path, fingerprint in tree_manifest(staging) if fingerprint is not None}
    executable = Path(exe).as_posix()
    if executable not in payload or installer_digest(staging / executable) != payload[executable]:
        raise ValueError("打包目录缺少要启动的冻结可执行文件")
    declared = result.get("payload", {})
    if not isinstance(declared, dict) or any(
        path not in payload or payload[path] != expected for path, expected in declared.items()
    ):
        raise ValueError("打包目录与适配器已声明的载荷哈希不一致")
    if "renderer_entry" not in result and "resources/app.asar" not in payload:
        raise ValueError("解包的应用须声明冻结的 renderer_entry 路径")
    return {**result, "payload": payload}


def freeze_portable_build_payload(manifest: dict, exe: str, *, workspace: Path,
                                  archive: Path, archive_sha256: str,
                                  build_to_payload: dict[str, str], approved_extras: dict[str, str] | None = None) -> dict:
    """Require the portable archive, staging payload and current build to agree."""
    if "payload_root" not in manifest:
        raise ValueError("便携包核对须声明真实待打包目录")
    frozen = freeze_installed_payload(manifest, exe)
    payload = frozen["payload"]
    extras = approved_extras or {}
    if any(payload.get(path) != digest for path, digest in extras.items()):
        raise ValueError("安装载荷附加文件与已登记的工具链摘要不一致")
    entry = frozen_renderer_entry(frozen) or "resources/app.asar"
    if entry not in build_to_payload.values() or len(build_to_payload) != len(set(build_to_payload.values())):
        raise ValueError("便携包的构建文件须唯一绑定并覆盖冻结的应用入口")

    def build_matches():
        for source, member in build_to_payload.items():
            if (not relative_check_path(source) or Path(source).as_posix() != source
                    or re.search(r'[<>:"\\|?*\x00-\x1f]', source) or member not in payload):
                raise ValueError("便携包的构建文件绑定路径无效")
            try:
                def resolve():
                    return ordinary_project_file(workspace, Path(source))

                with open_resolved_file(resolve) as (path, stream, original):
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
                    final = os.fstat(stream.fileno())
                    if (not resolve() or not os.path.samestat(original, path.stat())
                            or (original.st_size, original.st_mtime_ns) != (final.st_size, final.st_mtime_ns)
                            or actual != payload[member]):
                        raise ValueError(f"待打包文件与当前构建字节不一致：{source}")
            except (OSError, RuntimeError) as exc:
                raise ValueError(f"当前构建文件不可读或不是普通文件：{source}") from exc

    build_matches()
    verify_portable_zip(archive, {path: digest for path, digest in payload.items() if path not in extras},
                        expected_sha256=archive_sha256, staging=Path(manifest["payload_root"]).absolute())
    build_matches()
    return frozen


def installed_case_matches(event: dict, manifest: dict) -> bool:
    entry = manifest.get("renderer_entry")
    return (event["candidate"] == manifest["candidate"]
            and event["installer_sha256"] == manifest["installer_sha256"]
            and event.get("renderer_entry") == entry
            and event.get("renderer_entry_sha256") == (manifest["payload"][entry] if entry else None))


def exercise_installer(manifest, folder, exe, db, env, plan, capture):
    """Install and exercise the frozen candidate inside the supplied execution boundary."""
    if folder.resolve() != folder:
        raise SandboxUnavailable("隔离安装目录不能经过链接，试装未执行")
    setup = Path(manifest["installer"])
    expected_installer = manifest["installer_sha256"]
    if installer_digest(setup) != expected_installer:
        raise ValueError("安装包字节已变化")
    folder.mkdir(parents=True)
    local = folder / setup.name
    shutil.copyfile(setup, local)
    if digest(local) != expected_installer:
        raise ValueError("隔离目标上的安装包不匹配")
    dest = folder / "installed"
    profile = folder / "profile"
    proc = run([str(local), "/S", f"/D={dest}"], cwd=folder, timeout=120)
    if proc.returncode:
        raise RuntimeError(f"installer exit={proc.returncode}")
    for path, expected in manifest["payload"].items():
        target = dest / path
        if not target.is_relative_to(dest) or target.resolve(strict=True) != target:
            raise ValueError(f"安装载荷路径不属于本次安装目录：{path}")
        if digest(target) != expected:
            raise ValueError(f"安装文件哈希不匹配：{path}")
    renderer_entry = frozen_renderer_entry(manifest)
    renderer_file = dest / renderer_entry if renderer_entry else None
    result = exercise(dest / exe, profile, db, env, plan, capture, renderer_file=renderer_file)
    if renderer_file and digest(renderer_file) != manifest["payload"][renderer_entry]:
        raise ValueError("安装渲染入口在验收期间发生变化")
    if installer_digest(local) != expected_installer:
        raise ValueError("安装器验收期间发生变化")
    return {**result, "installed": str(dest / exe), "profile": str(profile)}


def isolated_case_identity(executor_id, run_id, receipt, manifest, plan_sha256):
    commit = manifest.get("source_commit")
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise ValueError("隔离 Windows 试装需要冻结的候选 Git 提交")
    return {"executor_id": executor_id, "run_id": run_id, "request_id": receipt,
            "source_commit": commit, "candidate": manifest["candidate"],
            "installer_sha256": manifest["installer_sha256"], "plan_sha256": plan_sha256}


def isolated_case_matches(proof, identity):
    return (isinstance(proof, dict) and set(proof) == {"request", "guest_id", "platform", "destroyed"}
            and proof["request"] == identity and proof["platform"] == "win32" and proof["destroyed"] is True
            and isinstance(proof["guest_id"], str)
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", proof["guest_id"]) is not None)


def installed_measurement_matches(measurement):
    required = {"installed", "profile", "database", "visits", "startup_processes", "assertions", "ok"}
    return (isinstance(measurement, dict) and required <= measurement.keys() <= required | {"seed"}
            and type(measurement["ok"]) is bool and isinstance(measurement["assertions"], list)
            and all(isinstance(step, dict) for step in measurement["assertions"]))


def read_installed_screenshot(root, shot):
    if not isinstance(shot, str) or not re.fullmatch(r"artifacts/[0-9a-f]{64}\.png", shot):
        return None
    path = root / shot
    if path.resolve() != path.absolute():
        return None
    data = read_regular_file(path, 32 * 1024 * 1024)
    if not data or not data.startswith(b"\x89PNG\r\n\x1a\n") or hashlib.sha256(data).hexdigest() != path.stem:
        return None
    return data


def installed_startup_processes_match(record, manifest, exe_name):
    visits = record.get("visits")
    processes = record.get("startup_processes")
    if (not isinstance(visits, list) or len(visits) < 2
            or any(type(pid) is not int or not 0 < pid < 2 ** 32 for pid in visits)
            or len(set(visits)) != len(visits) or not isinstance(processes, list)
            or len(processes) != len(visits)):
        return False
    installed = record.get("installed")
    if not isinstance(installed, str):
        return False
    path_type = PureWindowsPath if PureWindowsPath(installed).drive else Path
    exe = path_type(installed)
    relative = path_type(exe_name)
    if (not exe.is_absolute() or ".." in exe.parts or relative.anchor or not relative.parts
            or len(exe.parents) < len(relative.parts)):
        return False
    directory = exe.parents[len(relative.parts) - 1]
    if directory / relative != exe:
        return False
    entry = frozen_renderer_entry(manifest)
    renderer = installed_renderer_url(exe, directory / entry if entry else None)
    return all(
        isinstance(identity, dict) and type(identity.get("pid")) is int and identity["pid"] == pid
        and identity.get("executable") == str(exe)
        and isinstance(identity.get("renderer_url"), str) and renderer.match(identity["renderer_url"])
        for identity, pid in zip(processes, visits, strict=True)
    )


def isolated_assertions_match(root, assertions, plan):
    steps = plan.get("steps", [])
    if plan.get("restart") is not True or not steps:
        return False
    fresh = fresh_database_plan(plan)
    expected = []
    for visit in (1, 2):
        expected.extend((visit, index, step) for index, step in steps_for_visit(steps, visit))
        if fresh:
            database = fresh_database_assertion(fresh, steps, visit)
            expected.append((visit, database["step"], database["expected"]))
    if not isinstance(assertions, list) or len(assertions) != len(expected):
        return False
    for row, (visit, index, step) in zip(assertions, expected, strict=True):
        if (not isinstance(row, dict) or row.get("status") != "passed" or row.get("visit") != visit
                or row.get("step") != index or row.get("expected") != step):
            return False
        if step["op"] != "database" and not read_installed_screenshot(root, row.get("screenshot")):
            return False
    return True


class InstalledDelivery:
    """The host supplies a trusted build adapter; agents can only exercise a frozen installer."""
    def __init__(self, runtime, builder, exe, db_relative, env, typechecker=None, *,
                 isolated_executor=None, review_actor=None, inspect_actor=None):
        self.rt = runtime
        self.builder = builder
        self.typechecker = typechecker
        self.exe = exe
        self.db = db_relative
        self.env = env
        self.isolated_executor = isolated_executor
        self.review_actor = review_actor
        self.inspect_actor = inspect_actor

    def check_types(self, args):
        if self.typechecker is None:
            raise ValueError("此项目没有配置类型检查器")
        return self.typechecker()

    def current(self):
        records = self.rt.log.query(type="installer_frozen")
        if not records:
            raise ValueError("请先冻结候选")
        return records[-1]["manifest"]

    def freeze(self, args):
        actor = self.review_actor() if self.review_actor is not None else {}
        build = self.builder()
        if installer_digest(Path(build["installer"])) != build["installer_sha256"]:
            raise ValueError("安装文件与冻结清单不一致")
        m = freeze_installed_payload(build, self.exe)
        frozen_renderer_entry(m)
        prior = self.rt.log.query(type="installer_frozen") if actor else []
        same_candidate = prior and prior[-1]["manifest"] == m
        if same_candidate and prior[-1].get("worker_id") != actor["worker_id"]:
            raise ValueError("同一安装件已经交给独立验收实例，请续派原负责人")
        if not same_candidate:
            self.rt.log.append("installer_frozen", manifest=m, **actor)
        if "payload_root" in build or self.review_actor is not None:
            summary = {key: value for key, value in m.items() if key != "payload"}
            return {**summary, "payload_file_count": len(m["payload"])}
        return m

    def receipt(self, receipt_id):
        if not isinstance(receipt_id, str) or not re.fullmatch(r"[0-9a-f]{32}", receipt_id):
            raise ValueError("无效的回执编号")
        path = self.rt.dir / "artifacts" / f"acceptance-{receipt_id}.json"
        data = read_regular_file(path, 16*1024*1024)
        if not data:
            raise ValueError("无法读取该回执")
        if self.review_actor is not None:
            record = next((event for event in reversed(self.rt.log.query(type="installed_case"))
                           if event.get("receipt") == receipt_id), None)
            if not record or record.get("receipt_sha256") != hashlib.sha256(data).hexdigest():
                raise ValueError("独立安装回执与宿主保留的摘要不一致")
        return json.loads(data)

    def inspect(self, args):
        if self.inspect_actor is not None:
            self.inspect_actor()
        elif self.review_actor is not None:
            self.review_actor()
        r = self.receipt(args["receipt"])
        index = args.get("index", 0)
        if type(index) is not int or not 0 <= index < max(1, len(r["assertions"])):
            raise ValueError("index 超出回执范围")
        rows, image = r["assertions"], args.get("image")
        page = rows[index:index + (1 if image else 4)]
        if image and page and (shot := page[0].get("screenshot")):
            src = self.rt.dir / shot
            if src.resolve() != src.absolute() or not src.is_relative_to(self.rt.dir / "artifacts"):
                raise ValueError("截图路径不属于本轮验收附件")
            data = (read_installed_screenshot(self.rt.dir, shot) if self.review_actor is not None
                    else read_regular_file(src, 32*1024*1024))
            if not data or hashlib.sha256(data).hexdigest()!=src.stem:
                raise ValueError("截图不可读或指纹不一致")
            target = publish_receipt_image(bound_workspace() or self.rt.workspace.root, data)
            return f"@@IMAGE:{target}@@"
        if image:
            row, plan = (page[0] if page else {}), r.get("plan", {})
            check, observed = fresh_database_plan(plan), row.get("actual")
            if (not check or row.get("expected") != {"op": "database", **check}
                    or row.get("step") != len(plan["steps"]) + 1 or row.get("status") != "passed"
                    or "screenshot" in row or "capture_error" in row or not isinstance(observed, dict)
                    or not isinstance((after := observed.get("after")), dict)
                    or after.get("integrity") != "ok" or after.get("matched") is not True):
                raise ValueError("该步骤未执行或无截图")
        next_index = index + len(page)
        return {**{k:r[k] for k in ("receipt","candidate","case","ok","kind","error") if k in r},
                "database":r.get("database"), "schema":r.get("seed",{}).get("schema") if args.get("schema") else None,
                "total":len(rows), "assertions":[{**row, "image_available":bool(row.get("screenshot"))} for row in page],
                "next":next_index if next_index < len(rows) else None}

    def _measure_inside_executor(self, manifest, record, plan_sha256, past, capture):
        executor_id, run_case = self.isolated_executor
        identity = isolated_case_identity(executor_id, self.rt.dir.name, record["receipt"], manifest, plan_sha256)
        request = json.loads(json.dumps({"identity": identity, "manifest": manifest, "plan": record["plan"],
                                         "exe": self.exe, "database": self.db, "env": self.env}))
        reply = run_case(request, capture)
        if not isinstance(reply, dict):
            raise SandboxUnavailable("隔离 Windows 执行器未返回本轮回执")
        proof = reply.get("proof")
        seen = {event["isolated_windows"]["guest_id"] for event in past if event.get("isolated_windows")}
        if not isolated_case_matches(proof, identity) or proof["guest_id"] in seen:
            raise SandboxUnavailable("隔离 Windows 执行器未证实本轮请求和独立来宾销毁")
        measurement = reply.get("measurement")
        if not installed_measurement_matches(measurement):
            raise SandboxUnavailable("隔离 Windows 执行器未返回完整安装实测结果")
        if installer_digest(Path(manifest["installer"])) != identity["installer_sha256"]:
            raise ValueError("隔离 Windows 试装期间宿主安装包发生变化")
        if measurement["ok"] and record["formal"] and (
            not installed_startup_processes_match(measurement, manifest, self.exe)
            or not isolated_assertions_match(self.rt.dir, measurement["assertions"], record["plan"])
        ):
            raise SandboxUnavailable("隔离 Windows 缺少当前安装进程及完整正式断言证据")
        return {**measurement, "isolated_windows": proof}

    def verify(self,args):
        actor = self.review_actor() if self.review_actor is not None else {}
        m = self.current()
        if actor and self.rt.log.query(type="installer_frozen")[-1].get("worker_id") != actor["worker_id"]:
            raise ValueError("此安装包须由已绑定的独立验收实例继续检查")
        if args["candidate"] != m["candidate"]:
            raise ValueError("验收候选与冻结版本不一致")
        renderer_entry = frozen_renderer_entry(m)
        renderer_sha256 = m["payload"][renderer_entry] if renderer_entry else None
        plan, revision_reason = canonical_installed_plan(args["plan"], args.get("revision_reason", ""))
        steps, fresh_check, formal = validate_installed_plan(plan, isolated=self.isolated_executor is not None)
        past=self.rt.log.query(type="installed_case")
        predecessor=next((e for e in reversed(past) if e["formal"] and e["case"]==plan["case"]),None)
        plan_hash=installed_plan_digest(plan)
        if formal and predecessor and predecessor["plan_sha256"] != plan_hash and not revision_reason:
            previous = self.receipt(predecessor["receipt"])
            if not historical_installed_plan_matches(previous.get("plan"), predecessor["plan_sha256"], plan_hash):
                raise ValueError(f"场景计划已改变，请在与 plan 同层的 revision_reason 中说明；原回执 {predecessor['receipt']} 可逐条核对")
        if any(e["installer_sha256"]==m["installer_sha256"] and e.get("policy_blocked") for e in past):
            raise ValueError("该安装文件已有系统策略拒绝回执，原文件不能重复启动")
        receipt_id=uuid.uuid4().hex
        log=self.rt.log
        def capture(name,data):
            return log.artifact(hashlib.sha256(data).hexdigest()+".png",data,preserve_versions=True)
        r=dict(receipt=receipt_id,candidate=m["candidate"],installer_sha256=m["installer_sha256"],case=plan["case"],
               formal=formal,plan=plan,prior_receipt=predecessor["receipt"] if predecessor else None,
               revision_reason=revision_reason,assertions=[],**actor)
        if renderer_entry:
            r.update(renderer_entry=renderer_entry, renderer_entry_sha256=renderer_sha256)
        try:
            if self.isolated_executor is not None:
                r.update(self._measure_inside_executor(m, r, plan_hash, past, capture))
            else:
                root = self.rt.workspace.root.resolve()
                policy = current()
                if (platform != "win32" or not isinstance(policy, ProjectIsolation) or bound_workspace() != root
                        or policy.filesystem not in ("workspace", "temp") or policy.process == "none"):
                    raise SandboxUnavailable("未绑定可写的 Windows 项目沙箱，试装未执行")
                folder = root / ".forchat-sandbox-tmp" / "installed" / self.rt.dir.name / receipt_id
                r.update(exercise_installer(m, folder, self.exe, self.db, self.env, plan, capture))
            r["kind"]="passed" if r["ok"] else "assertion"
        except Exception as exc:
            kind = "blocked" if isinstance(exc, SandboxUnavailable) else "environment"
            r.update(ok=False,kind=kind,error=str(exc)[:1200],policy_blocked=getattr(exc,"winerror",None)==4551)
            if not r["assertions"]:
                for visit in range(1, 1+(2 if plan.get("restart") else 1)):
                    r["assertions"].extend(dict(step=i,visit=visit,expected=s,status="unreached")
                                           for i,s in steps_for_visit(steps,visit))
                    if fresh_check:
                        r["assertions"].append(fresh_database_assertion(fresh_check, steps, visit))
        body = json.dumps(r, ensure_ascii=False, indent=2).encode()
        path=log.artifact(f"acceptance-{receipt_id}.json",body,preserve_versions=True)
        isolated = {"isolated_windows": r["isolated_windows"]} if "isolated_windows" in r else {}
        if actor or isolated:
            isolated["receipt_sha256"] = hashlib.sha256(body).hexdigest()
        log.append("installed_case",receipt=receipt_id,path=path,case=plan["case"],formal=formal,ok=r["ok"],kind=r["kind"],
                   candidate=m["candidate"],installer_sha256=m["installer_sha256"],renderer_entry=renderer_entry,
                   renderer_entry_sha256=renderer_sha256,plan_sha256=plan_hash,policy_blocked=r.get("policy_blocked",False),
                   startup_processes=r.get("startup_processes", []), **isolated, **actor)
        failed=[s for s in r["assertions"] if s["status"]=="failed"]
        return {"receipt":receipt_id,"artifact":path,"case":plan["case"],"candidate":m["candidate"],"installer_sha256":m["installer_sha256"],
                "formal":formal,"ok":r["ok"],"kind":r["kind"],"error":r.get("error"),"total":len(r["assertions"]),
                "first_failure":failed[:1],"detail":"用 inspect_acceptance 按 index 分页核对所有步骤；image=true 打开对应截图",
                "steps":[[s["step"],s.get("label",s["expected"].get("op")),s["status"]] for s in r["assertions"]]}

    def signoff_problem(self):
        try:
            m = self.current()
        except ValueError as exc:
            return str(exc)
        try:
            if installer_digest(Path(m["installer"])) != m["installer_sha256"]:
                return "已验安装文件发生变化，须冻结新候选并复验"
        except ValueError as exc:
            return str(exc)
        except OSError:
            return "已验安装文件不可读取"
        latest={}
        for e in self.rt.log.query(type="installed_case"):
            if e["formal"]:
                latest[e["case"]] = e
        if not latest:
            return "缺独验者在已安装程序上执行的正式场景"
        pending=[name for name,e in latest.items() if not e["ok"] or not installed_case_matches(e, m)]
        return "下列场景仍失败或需要对当前包复验："+str(pending) if pending else None

    def tools(self):
        from .tool_bridge import bind_tool_context
        from .tools.installed import current_delivery

        tools = {}
        for name in ("freeze_installer", "inspect_acceptance", "verify_installed", "typecheck"):
            tools.update(bind_tool_context(name, current_delivery, self))
        return tools
