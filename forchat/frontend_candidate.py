"""Verify one committed TypeScript/Vite candidate against a host-frozen browser plan."""
import hashlib
import io
import json
import re
import tempfile
import uuid
import zipfile
import sys
from pathlib import Path

from . import subproc
from .atomic_file import read_regular_file, write_atomic_text
from .check_specs import check_key, relative_check_path
from .frontend_init_script import archived_case_init_scripts, validate_case_init_script
from .frontend_probe import RECEIPT_PATH, validate_probe, validate_viewport
from .heavy_node_commands import managed_install
from .isolation import ProjectIsolation, current, isolation_scope, workspace_scope
from .worktree import git_at
from .workspace_pnpm import workspace_project_root


class CandidateHostError(RuntimeError):
    """The host could not prepare an isolated checkout for the verifier."""


def check_recovery_workspaces(runtime):
    root = runtime.workspace.root.resolve()
    for worker in runtime.workers.values():
        if worker.workspace_path:
            location = Path(worker.workspace_path)
            if not location.is_absolute() or not location.resolve().is_relative_to(root):
                raise ValueError(f"{worker.id} 的持久化工作目录不属于本轮整合候选，拒绝恢复")


def read_saved_receipt(run_dir, name, *, frozen_plan=None):
    if not RECEIPT_PATH.fullmatch(name):
        raise ValueError("receipt 需要本轮浏览器工具返回的 file 字段，如 artifacts/candidate-0123456789ab-01234567/receipt.json。")
    data = read_regular_file(project_path(run_dir, name), 8 * 1024 * 1024)
    if data is None:
        raise ValueError("验收回执不可读")
    receipt = json.loads(data)
    if receipt.get("file") != name:
        raise ValueError("回执与指定位置不一致")
    if receipt.get("coverage")!="native_ipc" and frozen_plan is not None and receipt["plan_sha256"] == plan_fingerprint(frozen_plan):
        cases = {case["id"]:case for case in frozen_plan["cases"]}
        for row in receipt["checks"]:
            if not row["passed"] and "definition" not in row and row["id"] in cases:
                row["definition"] = cases[row["id"]]
                row["definition_source"] = "frozen_plan"
    return receipt


def browser_receipt_paths(run_dir, commit=None):
    prefix = f"candidate-{commit[:12]}-*" if commit else "candidate-*"
    for path in (run_dir / "artifacts").glob(f"{prefix}/receipt.json"):
        try:
            verified_path = project_path(run_dir, path.relative_to(run_dir).as_posix())
            yield verified_path.stat().st_mtime_ns, verified_path
        except (OSError, ValueError):
            continue


def bound_receipt_identity(binding, build):
    identity = {key: binding.get(key) for key in ("commit", "checkout", "coverage", "page_owner")}
    identity.update(plan_sha256=plan_fingerprint(binding["plan"]), verifier_build=build)
    return identity


def read_bound_receipt(run_dir, binding, build):
    """Find existing browser evidence for exactly the current verified binding."""
    plan = binding["plan"]
    identity = bound_receipt_identity(binding, build)
    for _, path in sorted(browser_receipt_paths(run_dir, binding["commit"]), reverse=True):
        try:
            receipt = read_saved_receipt(run_dir, path.relative_to(run_dir).as_posix(), frozen_plan=plan)
            if all(receipt.get(key) == value for key, value in identity.items()):
                return receipt
        except (AttributeError, OSError, TypeError, ValueError, KeyError):
            continue
    raise ValueError("当前候选没有可补读的同范围回执，请先执行冻结验收或指定已有的 receipt")


def verified_receipt_screenshot(run_dir, receipt, case_id):
    row = next((row for row in receipt["checks"] if row.get("id") == case_id), None)
    if row is None or not isinstance(row.get("screenshot"), str):
        available = ", ".join(row["id"] for row in receipt["checks"] if isinstance(row.get("screenshot"), str))
        raise ValueError("指定断言没有浏览器截图；screenshot_case 使用断言 id。"
                         + (f"本回执有截图的断言：{available[:1000]}。" if available else "请先补读回执查看实际失败。"))
    image = project_path(project_path(run_dir, receipt["file"]).parent, row["screenshot"])
    data = read_regular_file(image, 16 * 1024 * 1024)
    if data is None or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("浏览器截图不可读")
    digest = hashlib.sha256(data).hexdigest()
    if digest != row.get("image_sha256"):
        raise ValueError("浏览器截图与原始回执不一致")
    return data, digest


def open_receipt_screenshot(run_dir, receipt, case_id, workspace):
    data, digest = verified_receipt_screenshot(run_dir, receipt, case_id)
    target = project_path(workspace.resolve(), f".forchat-sandbox-tmp/receipt-images/{digest}.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    from .atomic_file import write_atomic_bytes
    write_atomic_bytes(target, data)
    return f"@@IMAGE:{target}@@"


def plan_fingerprint(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def verifier_build():
    digest = hashlib.sha256()
    for module in ("frontend_candidate.py", "frontend_contract_suite.py", "frontend_candidate_browser.py",
                   "frontend_init_script.py", "frontend_probe.py", "frontend_probe_cache.py",
                   "tools/page_interact.py", "tools/_candidate_browser.py",
                   "heavy_browser.py", "heavy_browser_binding.py",
                   "heavy_dependency_cache.py", "heavy_node_commands.py", "node_check_environment.py",
                   "sandbox_appcontainer.py", "exec.py", "native_ipc.py",
                   "check_assets/ipc_relay.cjs", "check_assets/native_ipc_main.cjs", "check_assets/vite_renderer.cjs"):
        path = Path(__file__).parent / module
        if path.is_file():
            digest.update(path.read_bytes())
    binary = Path(sys.executable).stat()
    digest.update(f"{binary.st_size}:{binary.st_mtime_ns}".encode())
    return digest.hexdigest()


def require_verified_candidate(runtime, *, accept_handoffs=True):
    repo = runtime.workspace.root
    with workspace_scope(repo), isolation_scope(ProjectIsolation(network="none")):
        head = git_at(repo,"rev-parse","HEAD",timeout=30)
        dirty = git_at(repo,"diff","--quiet","HEAD","--",timeout=30)
    if head.returncode or dirty.returncode:
        raise ValueError("整合候选尚有未提交更改或无法核对提交")
    sha = head.stdout.strip()
    for _, file in sorted(browser_receipt_paths(runtime.dir), reverse=True):
        receipt = json.loads(file.read_text("utf8"))
        if receipt.get("checkout",".") != "." or receipt.get("coverage") in {"page_scope", "supplemental"}:
            continue
        if receipt.get("passed") is True and receipt.get("commit")==sha and receipt.get("coverage","declared_suite")=="declared_suite":
            if not accept_handoffs:
                return receipt["archive_sha256"]
            submitted = {w.id:w.report.review_commit for w in runtime.workers.values()
                         if w.report and w.report.review_commit}
            with workspace_scope(repo), isolation_scope(ProjectIsolation(network="none")):
                accepted = {wid:commit for wid,commit in submitted.items()
                            if runtime.worktree_factory.contains(commit,sha,repo)}
            missing = submitted.keys() - accepted.keys()
            if missing:
                raise ValueError("验收候选未包含待签收提交：" + "、".join(sorted(missing)))
            if accepted:
                runtime.log.append("handoffs_accepted", candidate=sha, commits=accepted)
            return receipt["archive_sha256"]
        break
    raise ValueError("最终整合提交尚无完整通过的浏览器及类型检查回执")


def project_path(root, relative):
    if not isinstance(relative, str) or not relative or Path(relative).anchor or ":" in relative:
        raise ValueError("候选路径必须相对于项目")
    path = root / relative
    if path.resolve() != path.absolute() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("候选路径越界或穿过链接")
    return path


def validate_plan(plan, *, observation=False):
    from .frontend_candidate_browser import prepare_case_step

    if not isinstance(plan,dict) or not isinstance(plan.get("configs"),list) or not plan["configs"]:
        raise ValueError("需要完整的类型检查配置列表。configs 应为 tsconfig 文件路径数组，视口配置放在各 cases 条目中")
    if not all(isinstance(config,str) and config for config in plan["configs"]):
        raise ValueError("类型检查配置必须是非空文件名")
    if not isinstance(plan.get("vite_config"),str) or not plan["vite_config"]:
        raise ValueError("需要 Vite 配置")
    cases = plan.get("cases")
    if not isinstance(cases,list) or not cases:
        raise ValueError("需要浏览器断言")
    names = set([*plan["configs"],"web-build"])
    for key, kind in (("vitest","renderer-vitest"), ("ipc_probe","ipc-contract")):
        if key not in plan:
            continue
        suite=plan[key]
        if not isinstance(suite,dict) or not isinstance(suite.get("names"),list) or not suite["names"] or not all(
                isinstance(n,str) and n for n in suite["names"]):
            raise ValueError(f"{key} 需要冻结的用例清单")
        field = "script" if key == "ipc_probe" else "config"
        filename = suite.get(field)
        if (not isinstance(filename, str) or not filename or Path(filename).anchor
                or ":" in filename or ".." in Path(filename).parts):
            raise ValueError(f"{key}.{field} 须为候选内相对路径")
        if key=="ipc_probe" and not re.fullmatch("[a-f0-9]{64}",str(suite.get("sha256",""))):
            raise ValueError("IPC 行为检查需要脚本哈希")
        if key == "vitest" and "files" in suite:
            files = suite["files"]
            if (not isinstance(files, list) or not 1 <= len(files) <= 32
                    or any(not relative_check_path(file) or file.startswith("-") or ":" in file
                           or any(c in file for c in "*?\x00") or not re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", file)
                           for file in files)
                    or len(set(files)) != len(files)):
                raise ValueError("vitest.files 须为至多 32 个不同的项目内测试文件")
        if key == "vitest" and "file_hashes" in suite:
            frozen_files = suite["file_hashes"]
            if (not isinstance(frozen_files, dict) or not frozen_files
                    or any(file not in suite.get("files", []) or not isinstance(digest, str)
                           or not re.fullmatch(r"[0-9a-f]{64}", digest)
                           for file, digest in frozen_files.items())):
                raise ValueError("vitest.file_hashes 须将已声明的测试文件绑定到 SHA-256")
        if key == "vitest":
            from .frontend_contract_suite import validate_vitest_page_scopes

            validate_vitest_page_scopes(suite)
        names.add(kind)
    if "python_checks" in plan:
        checks = plan["python_checks"]
        if not isinstance(checks, list) or not 1 <= len(checks) <= 16:
            raise ValueError("python_checks 须冻结 1 至 16 个检查")
        for check in checks:
            if not isinstance(check, dict) or set(check) - {"id","script","sha256","cwd","args","timeout_seconds"}:
                raise ValueError("Python 检查只接受 id、script、sha256、cwd、args 和 timeout_seconds")
            identity = check.get("id")
            timeout = check.get("timeout_seconds", 120)
            operation = check_key(check)
            if (not isinstance(identity, str) or not identity.strip() or identity in names
                    or not operation or Path(operation[0]).suffix != ".py"
                    or any(":" in part or "\x00" in part for part in operation[:2])
                    or len(operation[2]) > 32 or any(len(arg)>1024 or "\x00" in arg for arg in operation[2])
                    or type(timeout) not in (int,float) or not 1 <= timeout <= 300
                    or not re.fullmatch("[a-f0-9]{64}",str(check.get("sha256","")))):
                raise ValueError("Python 检查需要唯一 id、候选内 .py 路径、脚本哈希和有效参数")
            names.add(identity)
    for case in cases:
        if (not isinstance(case,dict) or not isinstance(case.get("id"),str) or not case["id"]
                or case["id"] in names or not case.get("expected") or not case.get("ready")
                or not isinstance(case.get("steps"),list)
                or not all(isinstance(step,dict) for step in case["steps"])
                or not any(step.get("type")=="evaluate" and step.get("assert") is True for step in case["steps"])):
            raise ValueError("每项需要唯一编号、预期、就绪选择器和可执行断言")
        validate_viewport(case.get("viewport", [1280, 800]), f"{case['id']}.viewport")
        for index, step in enumerate(case["steps"], 1):
            try:
                prepare_case_step(step, observation=observation)
            except ValueError as exc:
                raise ValueError(f"{case['id']} 第 {index} 步：{exc}") from None
        route = case.get("route", "")
        query = case.get("query", "")
        if (not isinstance(query, str) or not isinstance(route, str)
                or route and (not route.startswith("#/") or "#" in query)):
            raise ValueError(f"{case['id']} 的 route 应为以 #/ 开头的站内页面，query 不应同时包含路由")
        owners = case.get("owners")
        if owners is not None and (not isinstance(owners, list) or not owners
                or any(not isinstance(owner, str) or not owner.startswith("owner:") or owner=="owner:" for owner in owners)
                or len(owners) != len(set(owners))):
            raise ValueError(f"{case['id']} 的 owners 须为不同的实际职责键")
        validate_case_init_script(case)
        names.add(case["id"])


def supplemental_plan(binding, probe):
    """Build one local observation without changing the binding's frozen suite."""
    from .tools.page_interact import _prepare_actions

    validate_probe(probe)
    plan = binding["plan"]
    base = next((case for case in plan["cases"] if case["id"] == probe["base_case_id"]), None)
    if base is None or binding.get("coverage") not in {"page_scope", "declared_suite"}:
        raise ValueError("补充取证只能使用本实例冻结范围内的用例；跨页交由统筹。")
    selectors = probe.get("selectors", [])
    actions = _prepare_actions(probe.get("steps", []))
    ready = {"type": "evaluate", "label": "当前候选页面仍可观察",
             "js": "() => Boolean(document.body)", "assert": True}
    if probe.get("pointer_down"):
        actions.append(ready)
    if selectors:
        observation = {"type": "observe_selectors", "label": "观察选择器匹配数", "selectors": selectors}
        if probe.get("bounds"):
            observation.update(bounds=True, label="观察选择器匹配数和边界")
        for field in ("computed_styles", "pointer_down", "pointer_release"):
            if field in probe:
                observation[field] = probe[field]
        actions.append(observation)
    if not probe.get("pointer_down"):
        actions.append(ready)
    case = {key: base[key] for key in ("id", "route", "query", "ready", "viewport", "owners", "init_script") if key in base}
    for field in ("viewport", "reduced_motion"):
        if field in probe:
            case[field] = probe[field]
    case.update(expected="在冻结路由执行补充动作并保留实际观测", steps=actions)
    supplement = {key: plan[key] for key in ("configs", "vite_config", "package_dir") if key in plan}
    supplement["cases"] = [case]
    validate_plan(supplement, observation=True)
    return supplement


def frozen_plan(seed, working_directory, *, required):
    for base in (seed, working_directory):
        if base is None:
            continue
        path = base / "forchat-input/frontend-acceptance.json"
        if not path.is_file():
            continue
        if path.resolve() != path.absolute():
            raise ValueError("验收配置不能经过链接")
        data = read_regular_file(path, 1024 * 1024)
        if data is None:
            raise ValueError("无法读取前端验收配置")
        validate_plan(json.loads(data))
        return data.decode("utf-8-sig")
    if required:
        raise ValueError("局部复验需要随项目提供 forchat-input/frontend-acceptance.json")
    return None


def reusable_failure(run_dir, commit, plan_digest, build, required_ids):
    _, latest = max(browser_receipt_paths(run_dir), default=(0, None))
    if latest is None:
        return None
    try:
        receipt = read_saved_receipt(run_dir, latest.relative_to(run_dir).as_posix())
        if (receipt["passed"] is not False or receipt["commit"] != commit
                or receipt["plan_sha256"] != plan_digest or receipt.get("verifier_build") != build):
            return None
        rows = receipt["checks"]
        failed = [row for row in rows if not row["passed"]]
        if ({row["id"] for row in rows} != required_ids or not failed
                or any(row.get("failure_kind") != "assertion" or not row.get("screenshot")
                       or row.get("screenshot_error") for row in failed)):
            return None
        for row in rows:
            if "screenshot" in row:
                data = read_regular_file(project_path(latest.parent, row["screenshot"]), 32 * 1024 * 1024)
                if data is None or hashlib.sha256(data).hexdigest() != row["image_sha256"]:
                    return None
        return {**receipt, "source": "unchanged_candidate_receipt"}
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _finish_receipt(run_dir, receipt_dir, receipt, required):
    rows = receipt["checks"]
    receipt["passed"] = len(rows) == len(required) and all(row["passed"] for row in rows) and {
        row["id"] for row in rows} == required
    receipt["file"] = (receipt_dir / "receipt.json").relative_to(run_dir).as_posix()
    write_atomic_text(run_dir / receipt["file"], json.dumps(receipt, ensure_ascii=False, indent=2))
    return receipt


def verify(repo, run_dir, plan, host_build=None, *, rerun_reason="", ref="HEAD", coverage="declared_suite", repository_root=None,
           native_profile=None, page_owner=None, probe_only=False, frozen_cache=None):
    from .frontend_candidate_browser import verify_pages
    from .frontend_contract_suite import run_contracts, select_contracts
    from .frontend_probe_cache import load_preview, preview_identity, publish_preview

    validate_plan(plan, observation=probe_only)
    supplemental = coverage == "supplemental"
    if ((coverage == "page_scope" and not page_owner) or (page_owner and (
            coverage not in {"page_scope", "supplemental"} or native_profile is not None
            or any(case.get("owners") != [page_owner] for case in plan["cases"])))):
        raise ValueError("单页验收必须绑定唯一页面职责")
    if probe_only and (not supplemental or len(plan["cases"]) != 1 or native_profile is not None):
        raise ValueError("补充取证只支持一次单用例浏览器观察")
    contracts = select_contracts(plan, page_owner, coverage=coverage, probe_only=probe_only)
    configs = [] if page_owner or probe_only else plan["configs"]
    network = getattr(current(),"network","none")
    repo, run_dir = repo.resolve(), run_dir.resolve()
    plan_digest = plan_fingerprint(plan)
    build = host_build or verifier_build()
    boundary=Path(repository_root or repo).resolve()
    if not repo.is_relative_to(boundary):
        raise ValueError("候选工作树越界")
    with workspace_scope(boundary), isolation_scope(ProjectIsolation(network="none")):
        if ref!="HEAD" and not re.fullmatch("[0-9a-f]{40,64}",ref):
            raise ValueError("候选必须绑定到提交")
        revision = git_at(repo, "rev-parse", "--verify", f"{ref}^{{commit}}", cwd=boundary,timeout=30)
        sha = revision.stdout.strip()
        if revision.returncode or not re.fullmatch("[a-f0-9]{40,64}", sha):
            raise ValueError(f"没有可验证的候选提交 {ref}：{revision.stderr.strip()}")
        required = {*configs, "web-build", *(case["id"] for case in plan["cases"])}
        if "vitest" in contracts:
            required.add("renderer-vitest")
        if "ipc_probe" in contracts:
            required.add("ipc-contract")
        required.update(check["id"] for check in contracts.get("python_checks", []))
        if native_profile is not None and native_profile.get("commit",sha)!=sha:
            raise ValueError("原生 IPC 派单提交与整合候选不一致")
        if native_profile is None and not probe_only and not rerun_reason and (previous := reusable_failure(run_dir, sha, plan_digest, build, required)):
            return previous
        archive = boundary / (".forchat-candidate-" + uuid.uuid4().hex + ".zip")
        try:
            result = git_at(repo, "archive", "--format=zip", "-o", archive.name, sha, cwd=boundary,timeout=90)
            if result.returncode:
                if "permission denied" in result.stderr.lower() or "access is denied" in result.stderr.lower():
                    raise CandidateHostError(result.stderr)
                raise ValueError(result.stderr)
            data = read_regular_file(archive,256*1024*1024)
            if data is None:
                raise ValueError("候选压缩包必须是普通文件且不能超过 256 MiB")
        finally:
            archive.unlink(missing_ok=True)
    prefix = "native-ipc-" if native_profile is not None else ("probe-" if probe_only else "candidate-")
    receipt_dir = run_dir / "artifacts" / (prefix + sha[:12] + "-" + uuid.uuid4().hex[:8])
    receipt_dir.mkdir(parents=True)
    receipt = {"commit":sha, "coverage":"native_ipc" if native_profile is not None else coverage, "checkout":repo.relative_to(boundary).as_posix(),
               "archive_sha256":hashlib.sha256(data).hexdigest(),
               "plan_sha256":plan_digest, "verifier_build":build, "checks":[]}
    if page_owner:
        receipt["page_owner"] = page_owner
    if rerun_reason:
        receipt["rerun_reason"] = rerun_reason
    rows = receipt["checks"]
    browser_options = {}
    if native_profile is None:
        try:
            scripts = archived_case_init_scripts(data, plan["cases"])
        except (ValueError, zipfile.BadZipFile) as exc:
            rows.append({"id": "candidate-preparation", "passed": False, "actual": str(exc)})
            return _finish_receipt(run_dir, receipt_dir, receipt, required)
        if scripts:
            browser_options["init_scripts"] = scripts
    preview = preview_identity(data, plan, build, receipt["archive_sha256"]) if native_profile is None else None
    if probe_only and preview and (cached := load_preview(run_dir, preview)):
        assets, asset_sha256 = cached
        receipt["dependency_lock_sha256"] = preview[1]["dependency_lock_sha256"]
        rows.append({"id": "web-build", "passed": True, "source": "retained_probe_assets",
                     "asset_sha256": asset_sha256, "actual": "复用了同一提交与锁文件构建的浏览器资产，未重复构建"})
        try:
            verify_pages(assets, plan["cases"], receipt_dir, rows, keep_route=True, **browser_options)
        except Exception as exc:
            rows.append({"id": "candidate-preparation", "passed": False, "actual": str(exc)})
        return _finish_receipt(run_dir, receipt_dir, receipt, required)
    try:
        with tempfile.TemporaryDirectory(prefix="fc-web-") as temporary:
            scratch = Path(temporary).resolve()
            src = scratch / "candidate"
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if sum(item.file_size for item in z.infolist()) > 768*1024*1024:
                    raise ValueError("候选展开超过 768 MiB")
                for item in z.infolist():
                    project_path(src,item.filename.rstrip("/"))
                z.extractall(src)
            package=project_path(src,plan.get("package_dir","."))
            dependency_root=workspace_project_root(package,src)
            flags={"--frozen-lockfile"}
            if dependency_root==package and package!=src and not (package/"pnpm-lock.yaml").exists():
                # Resolve only the selected renderer package, without modifying the candidate.
                flags=set()
            with workspace_scope(scratch), isolation_scope(ProjectIsolation(network=network)):
                preparation = managed_install(dependency_root, run_dir/"node-environments", flags,
                                              frozen_cache=frozen_cache, frozen_archive=True)
            if frozen_cache is not None:
                receipt["dependency_preparation"] = preparation
            receipt["dependency_lock_sha256"]=hashlib.sha256((dependency_root/"pnpm-lock.yaml").read_bytes()).hexdigest()
            node = dependency_root/"node_modules/.forchat-runtime/node.exe"
            if native_profile is not None:
                from .native_ipc import native_checks
                receipt["coverage"]="native_ipc"
                receipt["native_profile_sha256"]=plan_fingerprint(native_profile)
                receipt["file"]=(receipt_dir/"receipt.json").relative_to(run_dir).as_posix()
                try:
                    native_checks(src,node,plan,receipt_dir,receipt,native_profile)
                except (OSError,RuntimeError,ValueError,TimeoutError) as exc:
                    receipt.update(passed=False,error=str(exc))
                write_atomic_text(run_dir/receipt["file"],json.dumps(receipt,ensure_ascii=False,indent=2))
                return receipt
            with workspace_scope(scratch), isolation_scope(ProjectIsolation(network="none")):
                modules=(dependency_root/"node_modules").relative_to(src).as_posix()
                for config in configs:
                    project_path(src,config)
                    proc = subproc.run([str(node),modules+"/typescript/bin/tsc","-p",config,"--noEmit"],
                                       src,120)
                    rows.append({"id":config,"passed":proc.returncode==0,"exit":proc.returncode,
                                 "actual":(proc.stdout+proc.stderr)[-5000:]})
                run_contracts(src,node,modules,contracts,receipt_dir,rows)
                config = plan["vite_config"]
                project_path(src,config)
                dist = scratch/"web"
                build_script = scratch/"vite_renderer.cjs"
                build_script.write_bytes((Path(__file__).parent/"check_assets"/build_script.name).read_bytes())
                proc = subproc.run(
                    [str(node),"--preserve-symlinks","--preserve-symlinks-main","../"+build_script.name,
                     config,modules],src,120)
                rows.append({"id":"web-build","passed":proc.returncode==0,"exit":proc.returncode,
                             "actual":(proc.stdout+proc.stderr)[-5000:]})
            if proc.returncode==0:
                if dist.resolve() != dist or not dist.is_dir():
                    raise ValueError("未生成可打开的静态候选目录")
                if preview:
                    publish_preview(run_dir, preview, dist, receipt["dependency_lock_sha256"])
                if probe_only:
                    browser_options["keep_route"] = True
                verify_pages(dist, plan["cases"], receipt_dir, rows, **browser_options)
    except Exception as exc:
        rows.append({"id":"candidate-preparation","passed":False,"actual":str(exc)})
    return _finish_receipt(run_dir, receipt_dir, receipt, required)
