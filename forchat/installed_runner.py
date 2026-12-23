"""Run a goal-only installed-app delivery with an explicitly trusted local packaging adapter."""
import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

from .app_paths import app_data_dir, app_runs_dir
from .atomic_file import write_atomic_text
from .evaluation_cli import make_provider
from .installed_binding import (
    bind_runtime,
    pin_registration,
    pinned_registration,
    read_config,
    register,
    registered,
    registration_snapshot,
)
from .isolation import ProjectIsolation
from .policy import Policy
from .pricing import Pricing
from .primitives import EventLog, RunWorkspace
from .session_store import SessionStore
from .tool_bridge import build
from .workflow_package import SAFE_ID
from .workflows import Runtime, WorkflowDef


class InstalledRuntime(Runtime):
    def _tool_report(self, worker, tpl, args):
        reviewer = "verify_installed" in tpl.tools
        if (reviewer or tpl.required_review) and isinstance(args, dict):
            if args.get("verdict") == "PASS" and (problem := self.installed_delivery.signoff_problem()):
                return "错误："+problem
            if reviewer and isinstance(args.get("evidence", []),list):
                records = self.log.query(type="installed_case")
                for e in records:
                    if e["formal"]:
                        worker.remember_artifact(e["path"])
                if records:
                    last = records[-1]
                    pointer = f"回执 {last['receipt']}，用 inspect_acceptance 按 index 查看断言和实拍。"
                    args = {**args, "evidence": [*args.get("evidence", []),pointer]}
        return super()._tool_report(worker,tpl,args)

    def start(self, *args, **kwargs):
        return self._recover_installed(super().start(*args, **kwargs))

    def auto_resume(self, *args, **kwargs):
        return self._recover_installed(super().auto_resume(*args, **kwargs))

    def _recover_installed(self, root):
        # Allow another recovery only for a changed, actionable failure. A blocked
        # installer or the same unchanged failure needs a different dependency.
        while root.report.verdict!="PASS" and root.status != "killed":
            cases=[e for e in self.log.query(type="installed_case") if e["formal"]]
            current={e["case"]:e for e in cases}
            if not (bad:=next((e for e in reversed(cases) if current[e["case"]] is e and not e["ok"]),None)):
                break
            rec=self.installed_delivery.receipt(bad["receipt"])
            if rec.get("kind") != "assertion" or bad["candidate"] != self.installed_delivery.current()["candidate"]:
                break
            failed=next((s for s in rec["assertions"] if s["status"]=="failed"),{})
            key=[bad["candidate"],bad["case"],failed.get("step"),failed.get("expected")]
            if any(e["key"] == key for e in self.log.query(type="acceptance_recovery")):
                break
            self.log.append("acceptance_recovery",key=key,receipt=bad["receipt"])
            root=super().auto_resume("尚有可执行的失败用例。读取回执 "+bad["receipt"]+" 的实际失败断言，向原负责人派修；修复后由原独验复测。")
        from .installed_report import write_installed_report
        write_installed_report(self.dir)
        return root


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("config",type=Path)
    parser.add_argument("goal",nargs="?")
    parser.add_argument("--register",action="store_true",help="将本机适配器绑定到桌面项目入口")
    parser.add_argument("--resume",help="延续同一运行目录及责任人")
    parser.add_argument("--check-evidence", metavar="RUN", help="只读核对已登记项目的安装交付回执")
    parser.add_argument("--source-commit", help="只读核对所要求的完整 Git 提交")
    parser.add_argument("--workbench-run", metavar="RUN", help="独立复验本项目已核验的 Workbench 安装包")
    parser.add_argument("--profile", type=Path, help="绑定项目和会话的宿主目录")
    parser.add_argument("--runs-root", type=Path, help="Workbench 和安装验收的共同运行目录")
    args=parser.parse_args(argv)
    repo=Path(__file__).resolve().parent.parent
    profile = (args.profile or app_data_dir() / ".sessions").expanduser().resolve()
    runs_root = (args.runs_root or app_runs_dir()).expanduser().resolve()
    if args.check_evidence is not None or args.source_commit is not None:
        if not args.check_evidence or not args.source_commit or args.register or args.resume or args.goal or args.workbench_run:
            parser.error("只读核对需要项目 ID、--check-evidence 和 --source-commit")
        from .installed_evidence import installed_evidence_problem
        requirement = {"project_id": str(args.config), "profile": str(profile),
                       "installed_run_id": args.check_evidence}
        problem = installed_evidence_problem(runs_root, requirement, args.source_commit)
        print(json.dumps({"status": "pending", "reason": problem} if problem else {"status": "passed"},
                         ensure_ascii=False))
        return int(bool(problem))
    if args.workbench_run is not None and (
        not SAFE_ID.fullmatch(args.workbench_run) or args.register or args.resume or not args.goal
    ):
        parser.error("Workbench 安装复验需要运行编号和用户目标")
    binding = None
    if not args.config.is_file() and args.config.parent == Path("."):
        binding = registered(profile,str(args.config))
        args.config=Path(binding["config"])
    cfg,source,_=read_config(args.config)
    if args.register:
        binding = register(profile,args.config)
        if args.goal is None:
            return 0
    elif binding is None and (cfg.get("adapter_helpers") or cfg.get("isolated_windows_executor")):
        binding = registered(profile,cfg["project_id"])
    if not args.goal:
        parser.error("缺少用户目标")
    binding = binding if binding is not None else registration_snapshot(args.config)
    run_id=args.resume or "installed-"+uuid4().hex[:16]
    if not SAFE_ID.fullmatch(run_id) or not run_id.startswith("installed-"):
        raise ValueError("运行 ID 无效")
    folder=runs_root/run_id
    store=SessionStore(profile)
    project=next(x for x in store.list_projects() if x["id"]==cfg["project_id"])
    candidate = None
    if args.resume:
        session = store.session_for_run(run_id)
        if not session or session["project_id"] != project["id"]:
            raise ValueError("运行不属于此项目")
        if pinned_registration(folder) != binding:
            raise ValueError("安装目标绑定与运行开始时不同")
        staged = next((row for row in EventLog.iter_existing(folder, require_complete=True)
                       if row["type"] == "installed_workbench_staged"), None)
        if staged is not None:
            from .heavy_installed_release import _committed_candidate

            source = Path(staged["workspace"])
            if source.resolve(strict=True) != source or _committed_candidate(source) != staged["source_commit"]:
                raise ValueError("Workbench 安装复验所用源码候选已变化")
    if not args.resume:
        folder.mkdir(parents=True, exist_ok=False)
        pin_registration(folder, binding)
        if args.workbench_run is not None:
            from .heavy_installed_release import stage_workbench_installation

            manifest, source = stage_workbench_installation(
                folder.parent / args.workbench_run, folder, profile, project["id"],
            )
            candidate = manifest["candidate"]
            log = EventLog(folder)
            try:
                log.append("installed_workbench_staged", origin_run_id=args.workbench_run, workspace=str(source),
                           source_commit=manifest["source_commit"], installer_sha256=manifest["installer_sha256"])
                log.append("installer_frozen", manifest=manifest)
            finally:
                log.close()
    provider,model=make_provider()
    ext=build()
    policy=Policy(source)
    package=repo/"examples/workflows/installed-delivery/workflow.json"
    definition_path = folder / "workflow.json" if args.resume else package
    definition_text = definition_path.read_text(encoding="utf8")
    wf=WorkflowDef.from_dict(json.loads(definition_text),package.parent,known_tools=set(ext))
    if not args.resume:
        if candidate is not None:
            wf = wf.select_part("verify_workbench")
            definition_text = json.dumps(wf.to_dict(), ensure_ascii=False)
        write_atomic_text(folder / "workflow.json", definition_text)
        session=store.create(args.goal,project["id"],project["name"])
        store.attach_run(session["id"],run_id,brief=(args.goal,args.goal))
    rt=InstalledRuntime(wf,provider,folder,workspace=RunWorkspace.at(source),external_tools=ext,
                        model=model,guard=policy.check,pricing=Pricing.load(),isolation=ProjectIsolation())
    bind_runtime(rt,args.config.resolve(),registration=binding)
    try:
        print("RUN",run_id,flush=True)
        goal = args.goal
        if candidate is not None:
            goal = f"{goal}\n\n用 verify_installed 验收已冻结的 Workbench 安装候选 {candidate}。"
        root=rt.auto_resume(goal) if args.resume else rt.start(goal)
        print("RESULT",root.report.verdict,flush=True)
        return 0 if root.report.verdict=="PASS" else 1
    finally:
        rt.log.close()


if __name__=="__main__":
    sys.exit(main())
