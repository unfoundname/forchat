"""Bind frozen integration checks to an existing Heavy backend team in a journal fork."""
import json
import os
import shutil
import time
from pathlib import Path

from .check_evidence import candidate_fingerprints
from .checks import run_python_checks
from .isolation import ProjectIsolation, isolation_scope, memory_scope, workspace_scope
from .policy import Policy
from .primitives import EventLog, RunWorkspace
from .primitives.check_receipt import scope_baseline
from .primitives.runtime_recovery import journal_revision
from .provider_selection import model_binding
from .settings_store import SettingsStore
from .tool_bridge import build
from .workflows import Runtime, WorkflowDef


def original_team(source):
    created = [event for event in EventLog.iter_existing(source) if event["type"] == "worker_created"]
    leads = [e["worker_id"] for e in created if e["template"] == "backend_lead"]
    if len(leads) != 1:
        raise ValueError("Expected one backend lead in the source run")
    children = {}
    for event in created:
        if event.get("parent") == leads[0]:
            plan = event["dispatch_preflight"]
            children[event["worker_id"]] = [Path(p).relative_to(plan["slice_checkout"]).as_posix()
                                             for p in plan["outputs"]]
    if not children:
        raise ValueError("Source run has no backend owners")
    return leads[0], children


def recheck(source, output, boundary, tree, files):
    lead_id, owners = original_team(source)
    root = tree.relative_to(boundary).as_posix()
    dest = tree / "node_modules/.forchat-runtime/check.py"
    shutil.copyfile(Path(__file__).parent / "check_assets/node_integration.py.in", dest)
    script = dest.relative_to(boundary).as_posix()
    types = [name for name in files if Path(name).parent == Path(".") and
             name.startswith("tsconfig") and name.endswith(".json")]
    tests = [name for name in files if name.startswith("tests/") and not name.startswith("tests/ui/")
             and (".test." in name or ".spec." in name)]
    if not tests or not types:
        raise ValueError("No integration tests or TS projects found in candidate")
    stable = [f"{root}/{name}" for name in files if name.startswith(("tests/", "scripts/"))
              or name in types or name in {"package.json", "pnpm-lock.yaml", "vitest.config.ts"}]
    impl = [f"{root}/{name}" for name in files if name.startswith("src/")]
    def scope(test_files, candidates, typechecks=()):
        checks = [{"name": name, "script": script, "cwd": root, "args": ["typecheck", name]}
                  for name in typechecks]
        checks.append({"name": "Vitest integration", "script": script, "cwd": root, "args": ["vitest", *test_files]})
        return {"candidate_files": candidates, "baseline_files": stable, "checks": checks}
    scoped = {lead_id: scope(tests, impl, types)}
    writes = {}
    for wid, paths in owners.items():
        missing = sorted(set(paths).difference(files))
        if missing:
            raise ValueError(f"{wid} has declared outputs absent from the candidate: {missing}")
        owned_tests = [name for name in paths if name in tests]
        writes[wid] = [f"{root}/{p}" for p in paths if f"{root}/{p}" in impl]
        if not owned_tests or not writes[wid]:
            raise ValueError(f"{wid} has missing integration inputs; cannot issue a receipt")
        scoped[wid] = scope(owned_tests, writes[wid])
    writes[lead_id] = sorted(set(impl).difference(p for group in writes.values() for p in group))
    journal = output / "run"
    journal.mkdir()
    for f in ["events.jsonl", "tools.jsonl", "state.json"]:
        shutil.copyfile(source / f, journal / f)
    for directory in ["workers", "plans", "notes", "facts", "artifacts"]:
        if (source / directory).is_dir():
            shutil.copytree(source / directory, journal / directory)
    role = ("本轮仅验收当前整合候选。run_checks({}) 已自动绑定当前候选的测试和断言。"
            "以当轮工具回执为准。只在已分配源文件内修复，保留冻结测试。跨文件类型不一致时，"
            "将实际生产者、消费者和期望类型交给共享契约负责人，核验双向行为。"
            "如果用例的前置数据与原业务约束相冲突，报告冲突证据并保留约束。完成后 report。")
    raw = {"name": "backend-integration", "entry": "backend_lead", "limits": {
        "shared_workspace": True, "max_concurrent": len(owners)+1, "max_total_workers": len(
            [e for e in EventLog.iter_existing(source) if e["type"] == "worker_created"])},
        "workers": {"backend_lead": {"role": role+"先执行整体检查；失败按证据交回原编号，要求每个原负责人在当前整合树签收，最后重跑整体检查。",
            "require_checks": True, "require_delegated_pass": True, "can_spawn": ["project_slice"],
            "tools": ["read","edit_file","run_checks","spawn","send_worker","read_worker_report","wait_workers","report"]},
        "project_slice": {"role": role, "require_checks": True, "tools": ["read","edit_file","run_checks","report"]}}}
    external = {k:v for k,v in build().items() if k in {"read","edit_file","run_checks"}}
    wf = WorkflowDef.from_dict(raw, journal, known_tools=set(external))
    policy = Policy(boundary)
    def guard(name, arg, granted):
        if name == "spawn":
            return "此复验只允许续派原负责人"
        if name == "edit_file" and not granted:
            return "本实例没有可写实现文件"
        return policy.check(name, arg, granted if name == "edit_file" else ())
    SettingsStore()
    model = os.environ.get("FORCHAT_MODEL") or "deepseek-flash"
    rt = Runtime(wf, model_binding(attempts=1), journal, model=model, workspace=RunWorkspace(root=boundary),
                 external_tools=external, guard=guard, isolation=ProjectIsolation(), memory_mb=4096)
    for wid, check in scoped.items():
        w = rt.workers[wid]
        w.workspace_path = str(boundary)
        w.scope = writes[wid]
        w.check_scope = check
        w.pending_repair = {}
        w.dispatch_preflight = {"check_scope_baseline":scope_baseline(boundary, check)}
    lead = rt.workers[lead_id]
    rt._queue_input(lead, "整合树已准备，目标是本次所有 TS 工程和全部后端及网络用例通过。"
                    "原负责人与可写文件如下："+json.dumps(writes,ensure_ascii=False)+
                    "。派回时只交接本次失败或需复核的范围，沿用自动绑定的 run_checks。", kind="resume")
    rt._restore_revision = journal_revision(rt)
    start = time.time()
    (output / "start.json").write_text(json.dumps({"start":start,"model":model}), "utf8")
    try:
        rt.resume_worker(lead_id)
    finally:
        rt.log.close()
    events = [e for e in EventLog.iter_existing(journal) if e["ts"] >= start]
    reports = [e for e in events if e["type"]=="report"]
    latest = {e["worker_id"]:e["report"] for e in reports}
    with workspace_scope(boundary), isolation_scope(ProjectIsolation()), memory_scope(4096):
        independent = run_python_checks(scoped[lead_id]["checks"], boundary, 600)
    (output / "independent.json").write_text(json.dumps(independent, ensure_ascii=False, indent=2), "utf8")
    passed = independent["status"] == "pass"
    for wid, binding in scoped.items():
        report = latest.get(wid, {})
        receipt = report.get("check_receipt") or {}
        current = candidate_fingerprints(boundary, binding["candidate_files"])
        passed = passed and report.get("verdict") == "PASS" and current is not None and (
            receipt.get("candidate_files") == current
            and scope_baseline(boundary, binding) == rt.workers[wid].dispatch_preflight["check_scope_baseline"])
    evidence = {"passed":bool(passed),"seconds":time.time()-start,"reports":reports,
                "checks":[e for e in events if e["type"]=="checks_result"],
                "repairs":[e for e in events if e["type"]=="worker_followup_requested"]}
    (output / "result.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2), "utf8")
    return 0 if passed else 1
