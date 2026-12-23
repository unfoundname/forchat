"""命令行入口：跑一个 workflow。

    python -m forchat "你的目标"                    # 用默认 workflow 包
    python -m forchat --workflow examples/workflows/minimal/workflow.json "目标"

注意：这里只有"装配"，没有执行逻辑——执行只在 forchat/primitives/runtime.py 里有一份。
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

from forchat import (
    skills,
    tools,  # noqa: F401  (触发能力工具注册)
)

from .cli_status import USAGE, list_runs
from .mcp_bridge import close_all, connect_from_config
from .primitives import EventLog, Replay
from .run_definition import load_definition
from .runs import HISTORY_ONLY_MESSAGE, is_history_only
from .workflow_registry import BUILTIN_WORKFLOWS
from .workflows import Runtime, WorkflowDef, WorkflowError

DEFAULT_WORKFLOW = BUILTIN_WORKFLOWS / "minimal" / "workflow.json"


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("forchat")
    except Exception:                            # noqa: BLE001
        return "0.2.0"


def _check(path: Path) -> int:
    connect_from_config()          # 让校验看得到 MCP 工具；失败不影响本地工具
    try:
        workflow = load_definition(path)
    except WorkflowError as exc:
        print(f"[check] 失败：{exc}")
        return 2
    finally:
        close_all()

    print(f"[check] ok  name={workflow.name} version={workflow.version} entry={workflow.entry}")
    print(f"[check] limits={workflow.limits}")
    for name, tpl in workflow.workers.items():
        spawn = ", ".join(tpl.can_spawn) if tpl.can_spawn else "（叶子）"
        rounds = tpl.max_rounds if tpl.max_rounds is not None else "不限"
        print(
            f"  {name:12} spawn-> {spawn:20} tools={len(tpl.tools):2} "
            f"skills={tpl.skills or '[]'} max_rounds={rounds}"
        )
    return 0


def _print_plans(run_dir: Path) -> None:
    folder = run_dir / "plans"
    if not folder.is_dir():
        return
    paths = sorted(path for path in folder.glob("*.json") if path.is_file())
    if not paths:
        return
    print("\nworker plans：")
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        steps = data.get("steps") or []
        done = sum(1 for item in steps
                   if isinstance(item, dict) and item.get("status") in ("done", "completed"))
        open_count = len(data.get("open_questions") or [])
        goal = str(data.get("goal") or "")[:60]
        print(f"- {path.stem} v{data.get('revision', 0)} [{data.get('status', '?')}] "
              f"steps={done}/{len(steps)} open={open_count} {goal}")


def _inspect(run_dir: Path) -> int:
    if not (run_dir / "events.jsonl").is_file():
        print(f"没有事件流：{run_dir}")
        return 2
    replay = Replay(EventLog(run_dir))
    print(replay.tree())
    print()
    print(replay.summary())
    _print_plans(run_dir)
    print("\n最近事件：")
    print("\n".join(replay.review().splitlines()[-25:]))
    return 0


def _list_tools() -> None:
    from .tool_bridge import cli_tools
    from .workflows.model_tools import tool_library

    with cli_tools() as external:
        for spec in tool_library(external):
            item = spec["function"]
            name = item["name"]
            origin = "mcp" if name.startswith("mcp__") else "local"
            params = ", ".join(item["parameters"].get("properties", {})) or "-"
            print(f"{origin:5} {name:28} ({params})  {item.get('description', '')[:60]}")


def _list_plugins() -> None:
    from .plugin_inventory import list_services
    from .plugins import load_plugins

    found = load_plugins()
    list_services()
    for info in found:
        status = "ok" if not info.error else f"ERROR: {info.error}"
        tool_list = ", ".join(info.tools) or "-"
        print(f"{info.name:16} tools={tool_list}\n{'':16} {info.path}  [{status}]")


def _list_skills() -> None:
    found = skills.load_skills()
    if not found:
        print(f"（{skills.skills_dir()} 下没有技能）")
    for name, skill in found.items():
        print(f"{name:12} {skill.description}\n{'':12} {skill.path}")


def _list_workers() -> None:
    from .primitives.worker_catalog import load_worker_catalog

    try:
        catalog = load_worker_catalog()
    except Exception as exc:  # noqa: BLE001 - CLI 展示错误即可
        print(f"加载 worker 模板失败：{exc}")
        return
    if not catalog.entries:
        print(f"（{catalog.root} 下没有可复用 worker 模板）")
        return
    for name in catalog.names():
        entry = catalog.get(name) or {}
        row = catalog.summary(name)
        skills = ", ".join(entry.get("skills") or []) or "-"
        print(f"{name:16} 原模板 tools={len(entry.get('tools') or []):2d} skills={skills}")
        print(f"{'':16} {row['description']}")
        if capability := row.get("capability"):
            print(f"{'':16} 需求派工 skills={', '.join(capability['skills']) or '-'}")


def _assemble(workflow: WorkflowDef, run_dir: Path, *, receipt_only=None) -> Runtime:
    from forchat import subproc

    from .cli_resume import execution_paths
    from .exec import spawn as spawn_process
    from .policy import Policy
    from .pricing import Pricing
    from .provider_selection import model_binding, model_transport
    from .remote_executor import RemoteExecutor
    from .run_skills import frozen_skill_loader
    from .run_spend import RunSpend
    from .settings_store import SettingsStore
    from .tool_bridge import build as build_tools
    from .tool_bridge import build_skill_loader

    settings = SettingsStore()
    remote_dir = os.environ.get("FORCHAT_REMOTE_DIR", "").strip()
    remote_executor = RemoteExecutor(remote_dir) if remote_dir else None

    attempts = int(os.environ.get("FORCHAT_RETRIES", 2))
    external = build_tools()
    routes = settings.run_models(workflow, _stream_factory) if settings else None
    route = routes.select(workflow.entry) if routes else None
    provider = route.provider if route else model_binding(attempts=attempts)
    selected_model = route.model if route else os.environ.get("FORCHAT_MODEL", "deepseek-flash")

    pricing = Pricing.load()
    if pricing.known():
        print(f"[pricing] 已加载价目表：{', '.join(pricing.known())}")
    else:
        print("[pricing] 未配置价目表（pricing.json / FORCHAT_PRICING），成本显示为未知")

    workspace, worktrees, before_finish = execution_paths(workflow, run_dir)
    from .heavy_browser import bind_candidate_browser
    from .heavy_browser_binding import attach_reviewer
    from .heavy_check_scope import refresh_scope
    from .heavy_installed_release import attach_installed_release
    if workflow.name == "heavy" and workspace:
        external = bind_candidate_browser(external, workspace.root.resolve(), run_dir, receipt_only=receipt_only)
    runtime = Runtime(
        workflow,
        provider,
        run_dir,
        model=selected_model, providers=settings.providers(workflow=workflow) if settings else None,
        external_tools=external,
        skill_loader=frozen_skill_loader(run_dir, build_skill_loader()),
        guard=Policy(workspace.root if workspace else Path.cwd()).check,
        workspace=workspace,
        worktree_factory=worktrees,
        refresh_check_scope=refresh_scope if workflow.name=="heavy" else None,
        before_finish=before_finish,
        pricing=pricing if pricing.known() else None,
        facts_dir=os.environ.get("FORCHAT_FACTS_DIR") or None,
        stream_factory=route.stream_factory if route else model_transport(provider, selected_model, _stream_factory),
        worker_context=subproc.worker_context,
        cancel_processes=subproc.cancel_worker,
        process_workers=receipt_only is None and os.environ.get("FORCHAT_PROCESS_WORKERS") == "1",
        spawn_process=spawn_process,
        remote_executor=remote_executor,
    )
    runtime.worker_models = routes
    runtime.request_budget = RunSpend.load(run_dir, pricing)
    return attach_installed_release(attach_reviewer(runtime))


def _stream_factory(model):
    """FORCHAT_HARD_KILL=1 时把模型请求放进子进程，stop 可以真正 kill。"""
    if os.environ.get("FORCHAT_HARD_KILL") != "1" and not model.startswith("gpt-6"):
        return None
    from .stream_exec import ProcessStreamFactory

    return ProcessStreamFactory(model=model)


def _execute(
    workflow: WorkflowDef, run_dir: Path, goal: str | None, label: str = "run", resume: bool = False,
    continuation_options: dict | None = None
) -> int:
    try:
        runtime = _assemble(workflow, run_dir)
    except (OSError, ValueError) as exc:
        close_all()
        print(f"[{label}] 无法准备运行：{exc}")
        return 2
    print(f"[{label}] workflow={workflow.name} entry={workflow.entry} dir={run_dir}")
    if runtime.interrupted:
        names = ", ".join(runtime.interrupted[:5])
        more = f" 等 {len(runtime.interrupted)} 个" if len(runtime.interrupted) > 5 else ""
        print(f"[{label}] 上次中断的 worker：{names}{more}（从快照恢复）")

    try:
        root = runtime.auto_resume(goal, **(continuation_options or {})) if resume else runtime.start(goal)
    except KeyboardInterrupt:
        print("\n[abort] 被中断，事件流已落盘，可用 Replay 复查")
        return 130
    except RuntimeError as exc:
        print(f"[error] {exc}")
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI should not dump SDK tracebacks
        print(f"[error] {type(exc).__name__}: {exc}")
        if "Insufficient Balance" in str(exc) or "402" in str(exc):
            print("[hint] API 余额不足；先充值或更换 DEEPSEEK_API_KEY，再重跑。")
        return 2
    finally:
        close_all()          # MCP 子进程由装配层负责收尾，不留给 atexit

    print("\n" + Replay(runtime.log).tree())
    try:
        from .run_report import write_run_report

        write_run_report(runtime.dir)
    except Exception:
        pass
    report = root.report.to_dict() if root.report else {}
    print(f"\n[done] status={root.status} workers={len(runtime.workers)} 事件={len(runtime.log.read())}")
    print(f"[done] summary={report.get('summary', '')}")
    return 0 if root.status == "done" else 1


def _run_workflow(path: Path, goal: str, project: Path | None = None, *, part_id=None, verify_only=False) -> int:
    from .project_working_directory import worktree_mode
    from .run_skills import capture_skills
    from .run_snapshot import cli_runs_root, snapshot_workflow
    from .skills import package_skill_loader
    from .tool_bridge import build_skill_loader

    connect_from_config()                      # 先连 MCP，它的工具才算"已有能力"
    try:
        workflow = load_definition(path)
        if part_id is not None:
            workflow = workflow.select_part(part_id)
        if verify_only:
            from .project_task_workflow import verification_only
            workflow = verification_only(workflow)
    except WorkflowError as exc:
        close_all()
        print(f"workflow 配置有误：{exc}")
        return 2
    if workflow.name == "heavy":
        from .api_balance import require_heavy_balance

        try:
            require_heavy_balance("heavy")
        except RuntimeError as exc:
            close_all()
            print(f"[preflight] {exc}")
            return 2

    try:
        project = Path(os.path.abspath(project.expanduser())) if project is not None else None
        root = cli_runs_root(project)
        slug = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "-" for c in workflow.name).strip("-_") or "run"
        run_dir = root / f"{slug[:55]}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        loader = package_skill_loader(path.parent, build_skill_loader())
        snapshot_workflow(
            path, run_dir, seed=project, full_package=True, project_dir=project,
            git_workspace=worktree_mode(
                workflow, default=project is not None and not workflow.limits.get("shared_workspace")),
            frozen_definition=workflow.to_dict(), skill_snapshot=capture_skills(workflow, loader),
        )
    except (ValueError, OSError, RuntimeError) as exc:
        close_all()
        print(f"[run] 无法准备运行输入：{exc}")
        return 2
    return _execute(workflow, run_dir, goal)


def _resume(run_dir: Path, goal: str | None, **options) -> int:
    if is_history_only(run_dir):
        print(HISTORY_ONLY_MESSAGE)
        return 2
    snapshot = run_dir / "workflow.json"
    if not snapshot.is_file():
        print(f"运行目录里没有 workflow.json 快照：{run_dir}")
        return 2

    connect_from_config()
    try:
        workflow = load_definition(snapshot, run_snapshot=True)
    except WorkflowError as exc:
        close_all()
        print(f"workflow 快照有误：{exc}")
        return 2
    return _execute(workflow, run_dir, goal, label="resume", resume=True, continuation_options=options)


def _resume_worker(run_dir: Path, worker_id: str) -> int:
    """用快照或已核验的派发输入继续一个 Worker（同一 run 目录）。"""
    if is_history_only(run_dir):
        print(HISTORY_ONLY_MESSAGE)
        return 2
    snapshot = run_dir / "workflow.json"
    if not snapshot.is_file():
        print(f"运行目录里没有 workflow.json 快照：{run_dir}")
        return 2

    connect_from_config()
    try:
        workflow = load_definition(snapshot, run_snapshot=True)
    except WorkflowError as exc:
        print(f"[resume-worker] workflow 快照有误：{exc}")
        close_all()
        return 2

    try:
        runtime = _assemble(workflow, run_dir)
        worker = runtime.resume_worker(worker_id)
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        print(f"[resume-worker] {exc}")
        return 2
    finally:
        close_all()
    summary = (worker.report.summary if worker.report else "")[:200]
    print(f"[resume-worker] {worker_id} status={worker.status} {summary}")
    return 0 if worker.status == "done" else 1


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["--review-receipt"]:
        from .project_receipt_review import main as review
        raise SystemExit(review(args[1:], _assemble))
    if args[:1] == ["--integration-recheck"]:
        from .integration_recheck import main as integration_recheck
        raise SystemExit(integration_recheck(args[1:]))

    if args and args[0] in ("-h", "--help"):
        print(USAGE)
        return
    if args and args[0] in ("-V", "--version"):
        print(f"forchat {_version()}")
        return
    if args and args[0] == "--init":
        from .scaffold import init_project

        target = args[1] if len(args) > 1 else "hello-workflow"
        try:
            files = init_project(target)
        except FileExistsError as exc:
            print(f"[init] {exc}")
            return 2
        print(f"[init] 已生成最小 workflow：{target}")
        for path in files:
            print(f"  - {path}")
        print(f"下一步：python -m forchat --check {files[0]}")
        return
    if args and args[0] == "--demo":
        from forchat import exec as exec_mod

        demo = Path(__file__).resolve().parents[1] / "examples" / "run_demo.py"
        if not demo.is_file():
            print("[demo] 找不到 examples/run_demo.py（只在源码仓库可用）")
            return 2
        proc = exec_mod.run_simple([sys.executable, str(demo)], scrub=False, timeout=300)
        print(proc.stdout, end="")
        if proc.returncode:
            print(proc.stderr, file=sys.stderr)
        raise SystemExit(proc.returncode)
    if args and args[0] == "--tools":
        _list_tools()
        close_all()
        return
    if args and args[0] == "--skills":
        _list_skills()
        return
    if args and args[0] == "--workers":
        _list_workers()
        return
    if args and args[0] == "--batch":
        from .cli_batch import handle_batch

        raise SystemExit(handle_batch(args[1:]))
    if args and args[0] == "--validate-workflow":
        from .workflow_validation import handle_workflow_validation

        raise SystemExit(handle_workflow_validation(args[1:]))
    if args and args[0] == "--eval-worker":
        from .evaluation_cli import handle_evaluation

        raise SystemExit(handle_evaluation(args[1:]))
    if args and args[0] == "--plugins":
        _list_plugins()
        return
    if args and args[0] == "--mcp":
        clients = connect_from_config()
        print(f"已连接 {len(clients)} 个服务端" if clients else "没有连上任何 MCP 服务端")
        close_all()
        return
    if args and args[0] == "--supervise":
        from .supervisor import supervise

        port = int(args[1]) if len(args) > 1 else 8126
        supervise(port)
        return
    if args and args[0] == "--serve":
        port = int(args[1]) if len(args) > 1 else 8000
        from .server import serve

        connect_from_config()
        serve(port=port)
        return
    if args and args[0] == "--runs":
        raise SystemExit(list_runs())
    if args and args[0] in ("--status", "--watch", "--logs", "--report", "--stop", "--doctor", "--prune"):
        from .cli_status import handle_command

        code = handle_command(args)
        if code is not None:
            raise SystemExit(code)
    if args and args[0] == "--inspect":
        if len(args) < 2:
            print("--inspect 需要一个运行目录，可用 --runs 查找历史运行")
            return
        raise SystemExit(_inspect(Path(args[1])))
    if args and args[0] == "--check":
        if len(args) < 2:
            print("--check 需要一个 workflow 路径")
            return
        raise SystemExit(_check(Path(args[1])))
    if args and args[0] == "--resume-active":
        from .recovery import handle_command

        raise SystemExit(handle_command(args))
    if args and args[0] == "--installed-delivery":
        from .installed_runner import main as run_installed
        raise SystemExit(run_installed(args[1:]))
    if args and args[0] == "--resume-worker":
        if len(args) < 3:
            print("--resume-worker 需要 <运行目录> <worker-id>")
            return
        raise SystemExit(_resume_worker(Path(args[1]), args[2]))
    if args and args[0] == "--resume":
        from .cli_resume import arguments
        run_dir, goal, options = arguments(args[1:])
        raise SystemExit(_resume(run_dir, goal, **options))

    from .cli_resume import launch_arguments
    launch = launch_arguments(args, DEFAULT_WORKFLOW)
    goal = " ".join(launch.goal) or "跑通一次最小运行：派一个执行 worker，完成后自动派生 review"
    raise SystemExit(_run_workflow(launch.workflow, goal, launch.project_dir,
                                   part_id=launch.part, verify_only=launch.verify_only))


if __name__ == "__main__":
    main()
