"""Run frozen checks and inventoried suites on the verifier's snapshot."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess

from . import subproc
from .atomic_file import read_regular_file
from .check_evidence import file_fingerprints
from .isolation import workspace_scope


def validate_vitest_page_scopes(suite):
    """A page may execute only its assigned subset of the frozen Vitest inventory."""
    if "page_scopes" not in suite:
        return
    scopes = suite["page_scopes"]
    if not isinstance(scopes, dict) or not scopes:
        raise ValueError("vitest.page_scopes 需要按页面职责声明 Vitest 范围")
    assigned = {"files": set(), "names": set()}
    for owner, scope in scopes.items():
        if (not isinstance(owner, str) or not owner.startswith("owner:") or not owner[6:].strip()
                or not isinstance(scope, dict) or set(scope) != set(assigned)):
            raise ValueError("vitest.page_scopes 需要页面职责、测试文件及用例名")
        for field, taken in assigned.items():
            items = scope[field]
            if (not isinstance(items, list) or not items or any(not isinstance(item, str) for item in items)
                    or len(set(items)) != len(items) or not set(items).issubset(suite.get(field, []))
                    or taken.intersection(items)):
                raise ValueError(f"vitest.page_scopes 的 {field} 须来自冻结清单且各页面互不重叠")
            taken.update(items)


def select_contracts(plan, page_owner, *, coverage, probe_only):
    if probe_only or (page_owner and coverage != "page_scope"):
        return {}
    if not page_owner:
        return plan
    vitest = plan.get("vitest", {})
    if scope := vitest.get("page_scopes", {}).get(page_owner):
        pins = vitest.get("file_hashes", {})
        scoped = {"config": vitest["config"], **scope}
        if selected := {file: pins[file] for file in scope["files"] if file in pins}:
            scoped["file_hashes"] = selected
        return {"vitest": scoped}
    return {}


def run_contracts(src, node, modules, plan, output, rows):
    for key, check_id in (("vitest", "renderer-vitest"), ("ipc_probe", "ipc-contract")):
        if key not in plan:
            continue
        try:
            _run_suite(src, node, modules, {key: plan[key]}, output, rows)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            rows.append({"id": check_id, "passed": False, "actual": str(exc)})
    if checks := plan.get("python_checks"):
        _run_python_plan(src, checks, output, rows)


def _run_python_plan(src, checks, output, rows):
    from .checks import run_python_checks
    from .frontend_candidate import project_path

    details = []
    for check in checks:
        identifier = check["id"]
        try:
            script = project_path(src, check["script"])
            script_bytes = read_regular_file(script, 2 * 1024 * 1024)
            if script_bytes is None or hashlib.sha256(script_bytes).hexdigest() != check["sha256"]:
                raise ValueError("Python 检查脚本与冻结哈希不一致")
            project_path(src, check.get("cwd", "."))
            command = {field: check[field] for field in ("script", "cwd", "args") if field in check}
            with workspace_scope(src):
                result = run_python_checks([{**command, "name":identifier}], src, check.get("timeout_seconds", 120))
            evidence, = result["checks"]
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            evidence = {"name":identifier, "status":"fail", "returncode":None, "error":str(exc)}
        details.append(evidence)
        observed = evidence.get("error") or (evidence.get("stdout","") + evidence.get("stderr",""))
        rows.append({"id":identifier,"passed":evidence["status"]=="pass","exit":evidence["returncode"],
                     "script_sha256":check["sha256"],"actual":observed[-4500:],"details":"python-checks.json"})
    (output/"python-checks.json").write_text(json.dumps(details,ensure_ascii=False,indent=2),"utf8")


def _vitest_files_match(data, stdout, src, requested):
    # Node may see the archived project through an AppContainer drive alias.
    marker = "FORCHAT_VITEST_ROOT "
    announced = next((line[len(marker):] for line in stdout.splitlines() if line.startswith(marker)), None)
    root = Path(json.loads(announced)) if announced else src
    try:
        seen = [Path(result["name"]).relative_to(root).as_posix() for result in data.get("testResults", [])]
    except (KeyError, TypeError, ValueError):
        return False
    return sorted(seen) == sorted(requested)


def _run_suite(src, node, modules, plan, output, rows):
    from .frontend_candidate import project_path
    if suite := plan.get("vitest"):
        config = project_path(src, suite["config"]).relative_to(src).as_posix()
        files = suite.get("files", [])
        if any(not project_path(src, path).is_file() for path in files):
            raise ValueError("候选缺少冻结的 Vitest 文件")
        if frozen_files := suite.get("file_hashes"):
            current_files = file_fingerprints(src, list(frozen_files)) or {}
            if current_files != frozen_files:
                changed = sorted(file for file, digest in frozen_files.items() if current_files.get(file) != digest)
                raise ValueError("Vitest 测试内容与冻结哈希不一致：" + "、".join(changed))
        report = src / ".forchat-vitest.json"
        if report.exists():
            raise ValueError("候选不应包含宿主临时 Vitest 回执")
        command = [str(node), "--preserve-symlinks", "--preserve-symlinks-main", "-e",
            "const p=require('node:path'),u=require('node:url');const [entry,...args]=process.argv.slice(1);"
            "console.log('FORCHAT_VITEST_ROOT '+JSON.stringify(process.cwd()));"
            "process.argv=[process.execPath,p.resolve(entry),...args];import(u.pathToFileURL(p.resolve(entry)))",
            modules+"/vitest/vitest.mjs","run","-c",config,"--pool=threads","--no-file-parallelism",
            "--no-passWithNoTests","--reporter=json","--outputFile",report.name,*files]
        if files:
            with workspace_scope(src):
                result = subproc.run(command,src,240)
        else:
            result = subproc.run(command,src,240)
        data = json.loads(report.read_text("utf8")) if report.is_file() else {}
        cases = [{"name": t["fullName"],"status": t["status"],
                  "diagnostic": (t.get("failureMessages") or [""])[0].split("\n\n")[0][:900]}
                 for f in data.get("testResults",[]) for t in f.get("assertionResults",[])]
        inventory = Counter(t["name"] for t in cases)
        required = set(suite["names"])
        matches = (all(inventory[name] == 1 for name in required) if files
                   else inventory == Counter(suite["names"]))
        files_match = not files or _vitest_files_match(data, result.stdout, src, files)
        passed = (result.returncode==0 and data.get("success") is True and matches and files_match
                  and all(t["status"]=="passed" for t in cases))
        frozen_passed = {t["name"] for t in cases if t["name"] in required and t["status"] == "passed"}
        extra = [t for t in cases if t["name"] not in required]
        count = f"{len(frozen_passed)}/{len(required)}"
        if extra:
            count += f"；附加用例 {sum(t['status']=='passed' for t in extra)}/{len(extra)}"
        findings = [t["name"]+": "+t["diagnostic"] for t in cases if t["status"]!="passed"]
        if not matches:
            findings += [f"{name} 实际出现 {inventory[name]} 次" for name in sorted(required) if inventory[name] != 1]
        (output/"vitest.json").write_text(json.dumps(cases,ensure_ascii=False,indent=2),"utf8")
        rows.append({"id":"renderer-vitest","passed":passed,"exit":result.returncode,"inventory_matches":matches,
                     **({"files_match":files_match,"files":files} if files else {}),
                     "actual":f"{count}；"+
                     ("; ".join(findings)[:3500]
                      if cases else (result.stdout+result.stderr)[-2000:]),"details":"vitest.json"})
    if spec := plan.get("ipc_probe"):
        probe = project_path(src, spec["script"])
        if hashlib.sha256(probe.read_bytes()).hexdigest()!=spec["sha256"]:
            raise ValueError("IPC 行为检查与冻结版本不一致")
        result = subproc.run([str(node),"--preserve-symlinks","--preserve-symlinks-main","-e",
                              "require(require('node:path').resolve(process.argv[1]))",spec["script"]],src,180)
        (output/"ipc.jsonl").write_text(result.stdout,"utf8")
        receipts=[json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"ipc_case":')]
        passed=(result.returncode==0 and sorted(r["ipc_case"] for r in receipts)==sorted(spec["names"])
                and all(r.get("passed") is True for r in receipts))
        rows.append({"id":"ipc-contract","passed":passed,"exit":result.returncode,"details":"ipc.jsonl",
                     "actual": f"{sum(r.get('passed') is True for r in receipts)}/{len(spec['names'])} "+
                               (result.stderr[-2000:] if not passed else "")})
