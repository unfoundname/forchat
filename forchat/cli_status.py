"""CLI diagnostics and run status. No execution logic lives here."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, deque
from pathlib import Path
from tempfile import NamedTemporaryFile

from .api_balance import api_balance
from .app_paths import app_data_dir, app_runs_dir
from .primitives import EventLog
from .primitives.worker_events import observe_stopped_workers, project_worker_events
from .run_guard import disk_free_mb
from .runs import (
    detached_executor_status,
    is_run_directory,
    prune,
    run_directories,
    run_finish_is_current,
)

USAGE = """用法:
  python -m forchat [目标]
  python -m forchat --workflow <path> [--project-dir <现有项目>] [目标]
  python -m forchat --workflow <Heavy workflow> --verify-only [--project-dir <现有项目>] [目标]
                               完整 Heavy 仅交付独立验收通过的源码
  python -m forchat --integration-recheck PROJECT REF SOURCE_RUN OUTPUT [--scaffold-ref REF]
                               在独立候选中准备 pnpm 环境，由原后端负责人联测
  python -m forchat --batch <submit|status|retry>   批量交付项目
  python -m forchat --tools     列出能力工具（含 MCP）
  python -m forchat --skills    列出已加载技能
  python -m forchat --workers   列出可复用 worker 模板（workers/）
  python -m forchat --eval-worker <name> --case <path> [--repeat N] [--output DIR]
                               独立评测叶子 worker，外部检查产物与报告
  python -m forchat --plugins   列出用户插件（plugins/）
  python -m forchat --mcp       连接 mcp_servers.json 里的服务端
  python -m forchat --inspect <run-dir>   复查一次历史运行
  python -m forchat --runs      列出历史运行（状态/worker 数/token/耗时）
  python -m forchat --status <run> [--json]   查看单个 run 的状态/verdict
  python -m forchat --watch <run> [--interval 3]   持续查看 run 状态
  python -m forchat --logs <run> [--limit 30]   查看最近事件
  python -m forchat --report <run>   按运行日志查看报告
  python -m forchat --stop <run> [--server URL]   停止一个活跃 run
  python -m forchat --doctor [--json] [--api]   检查 key、目录、磁盘和 API 余额
  python -m forchat --prune [--keep N] [--days D] [--yes]   清理旧运行（默认 dry-run）
  python -m forchat --serve [port]       启动 HTTP/SSE 服务（默认 8000，仅绑定本机）
  python -m forchat --supervise [port]   守护 server：崩溃后自动重启
  python -m forchat --resume-active [--recent MIN] [--dry-run]   恢复最近中断的 run
  python -m forchat --check <workflow>   只校验 workflow 配置，不跑模型
  python -m forchat --validate-workflow <package> --plan <json>   先测单 worker，再验整包
  python -m forchat --resume <run-dir> [目标]   在同一个运行目录上继续推进
  python -m forchat --resume-worker <run-dir> <worker-id>   根据快照或已保存的派发输入继续某个 worker
  python -m forchat --review-receipt <receipt.json>   从项目目录让原统筹和独验负责人只读复核回执
  python -m forchat --version   打印版本
  python -m forchat --init <dir>   生成一个最小 workflow 包
  python -m forchat --demo   跑一次假 provider 的端到端 demo（不需要 key）
"""


def list_runs(base: Path | None = None, limit: int = 20) -> int:
    """列出历史运行：状态、worker 数、token、耗时，不需要 API key。"""
    root = app_runs_dir() if base is None else Path(base)
    if not root.is_dir():
        print(f"（没有 {root} 目录）")
        return 0
    runs = run_directories(root)
    if not runs:
        print(f"（{root} 下没有运行记录）")
        return 0
    print(f"{'run':38} {'status':12} {'workers':>7} {'tokens':>16} {'耗时(s)':>8}")
    for run_dir in runs[:limit]:
        executor = detached_executor_status(run_dir)
        last = project_worker_events(EventLog.iter_existing(run_dir)).finished
        if not run_finish_is_current(last is not None, executor):
            print(f"{run_dir.name:38} {executor:12} {'-':>7} {'-':>16} {'-':>8}")
            continue
        tokens = f"{last.get('total_tokens', '-')}/{last.get('budget_limit') or '-'}"
        print(f"{run_dir.name:38} {str(last.get('status', '-')):12} "
              f"{last.get('workers', '-'):>7} {tokens:>16} {last.get('elapsed', '-'):>8}")
    if len(runs) > limit:
        print(f"...（共 {len(runs)} 次运行，只显示最近 {limit} 次）")
    return 0


def resolve_run(value: str, runs_root: Path | None = None) -> Path | None:
    path = Path(value)
    if is_run_directory(path):
        return path
    roots = (runs_root,) if runs_root is not None else (app_runs_dir(), app_data_dir() / "runs", Path(".runs"))
    for root in roots:
        candidate = root / value
        if is_run_directory(candidate):
            return candidate
    return None


def run_status(run_dir: Path) -> dict:
    executor = detached_executor_status(run_dir)
    view = observe_stopped_workers(project_worker_events(EventLog.iter_existing(run_dir)), executor)
    last = view.finished if run_finish_is_current(view.finished is not None, executor) else None
    last_report = view.latest_report(root_only=True)
    status = str(last.get("status") or "done") if last else executor
    worker_status = {wid: row["status"] for wid, row in view.workers.items()}
    if status == "interrupted":
        worker_status = {
            wid: "interrupted" if value in ("pending", "queued", "running") else value
            for wid, value in worker_status.items()
        }
    counts = Counter(worker_status.values())
    age = max(0.0, time.time() - view.last_ts) if view.last_ts > 0 else None
    verdict = last_report.get("verdict") if last_report else None
    if verdict == "PASS" and status != "done":
        verdict = "PASS (invalid: run failed)" if last else "PASS (unconfirmed)"
    return {
        "run": run_dir.name,
        "status": status,
        "finished": last is not None,
        "workers": len(worker_status),
        "worker_status": worker_status,
        "counts": dict(counts),
        "last_event_age_s": round(age, 1) if age is not None else None,
        "elapsed_s": last.get("elapsed") if last else None,
        "tokens": last.get("total_tokens") if last else None,
        "budget_limit": last.get("budget_limit") if last else None,
        "verdict": verdict,
        "summary": (last_report.get("summary") if last_report else "")[:1000],
        "failed": [wid for wid, value in worker_status.items() if value in ("failed", "killed")],
        "running": [wid for wid, value in worker_status.items() if value == "running"],
    }


def print_run_status(run_dir: Path, as_json: bool = False) -> int:
    data = run_status(run_dir)
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _print_status(data)
    return 0


def _print_status(data: dict) -> None:
    print(f"run       {data['run']}")
    print(f"status    {data['status']}")
    print(f"workers   {data['workers']}  {data['counts']}")
    age = data["last_event_age_s"]
    print(f"last event {age}s ago" if age is not None else "last event ?")
    if data["elapsed_s"] is not None:
        print(f"elapsed   {data['elapsed_s']}s")
        print(f"tokens    {data['tokens']}/{data['budget_limit']}")
    if data["verdict"] is not None:
        print(f"verdict   {data['verdict']}")
        print(f"summary   {data['summary']}")
    if data["running"]:
        label = "last seen " if data["status"] == "unknown" else "running   "
        print(label + ", ".join(data["running"][:20]))
    if data["failed"]:
        print("failed    " + ", ".join(data["failed"][:20]))


def watch_run(run_dir: Path, interval: float = 3.0) -> int:
    while True:
        data = run_status(run_dir)
        _print_status(data)
        if data["finished"] or data["status"] == "interrupted":
            return 0
        print()
        time.sleep(max(1.0, interval))


def print_run_logs(run_dir: Path, limit: int = 30) -> int:
    events = deque(EventLog.iter_existing(run_dir), maxlen=max(1, limit))
    if not events:
        print("（没有事件）")
        return 0
    for event in events:
        timestamp = time.strftime("%H:%M:%S", time.localtime(float(event.get("ts", 0))))
        kind = event.get("type", "?")
        worker = event.get("worker_id", "-")
        detail = event.get("status") or event.get("tool") or event.get("error") or ""
        print(f"{timestamp} {kind:20} {worker:18} {str(detail)[:100]}")
    return 0


def stop_run(run_dir: Path, server: str = "http://127.0.0.1:8126") -> int:
    url = server.rstrip("/") + f"/runs/{run_dir.name}/stop"
    request = urllib.request.Request(url, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read() or b"{}")
    except (OSError, ValueError) as exc:
        print(f"[stop] 无法连接 {server}: {exc}")
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def show_run_report(run_dir: Path) -> int:
    from .run_report import render_run_report

    print(render_run_report(run_dir), end="")
    return 0


def prune_runs(args: list[str]) -> int:
    keep = int(args[args.index("--keep") + 1]) if "--keep" in args else 20
    days = float(args[args.index("--days") + 1]) if "--days" in args else None
    yes = "--yes" in args
    victims, freed = prune(app_runs_dir(), keep_last=keep, older_than_days=days, dry_run=not yes)
    action = "删除" if yes else "计划删除（加 --yes 才真删）"
    print(f"[prune] {action} {len(victims)} 个运行，{freed / 1024 / 1024:.1f} MB")
    for item in victims[:20]:
        print(f"  - {item.name}")
    if len(victims) > 20:
        print(f"  ...（共 {len(victims)} 个）")
    return 0


def handle_command(args: list[str]) -> int | None:
    """Handle status/watch/logs/doctor; return None when not ours."""
    if args[0] == "--status":
        values = [item for item in args[1:] if not item.startswith("--")]
        if not values:
            print("--status 需要一个运行 ID 或运行目录")
            return 2
        run_dir = resolve_run(values[0])
        if run_dir is None:
            print(f"找不到 run：{values[0]}")
            return 2
        return print_run_status(run_dir, as_json="--json" in args)
    if args[0] == "--watch":
        if len(args) < 2:
            print("--watch 需要一个 run id")
            return 2
        interval = 3.0
        if "--interval" in args:
            try:
                interval = float(args[args.index("--interval") + 1])
            except (ValueError, IndexError):
                print("--interval 需要数字")
                return 2
        run_dir = resolve_run(args[1])
        if run_dir is None:
            print(f"找不到 run：{args[1]}")
            return 2
        return watch_run(run_dir, interval)
    if args[0] == "--logs":
        if len(args) < 2:
            print("--logs 需要一个 run id")
            return 2
        limit = 30
        if "--limit" in args:
            try:
                limit = int(args[args.index("--limit") + 1])
            except (ValueError, IndexError):
                print("--limit 需要整数")
                return 2
        run_dir = resolve_run(args[1])
        if run_dir is None:
            print(f"找不到 run：{args[1]}")
            return 2
        return print_run_logs(run_dir, limit)
    if args[0] == "--report":
        if len(args) < 2:
            print("--report 需要一个 run id")
            return 2
        run_dir = resolve_run(args[1])
        if run_dir is None:
            print(f"找不到 run：{args[1]}")
            return 2
        return show_run_report(run_dir)
    if args[0] == "--stop":
        if len(args) < 2:
            print("--stop 需要一个 run id")
            return 2
        run_dir = resolve_run(args[1])
        if run_dir is None:
            print(f"找不到 run：{args[1]}")
            return 2
        server = "http://127.0.0.1:8126"
        if "--server" in args:
            server = args[args.index("--server") + 1]
        return stop_run(run_dir, server)
    if args[0] == "--doctor":
        return doctor(as_json="--json" in args, api="--api" in args)
    if args[0] == "--prune":
        return prune_runs(args)
    return None


def doctor(as_json: bool = False, api: bool = False) -> int:
    from .settings_store import SettingsStore
    from .workflow_registry import BUILTIN_WORKFLOWS

    checks: list[tuple[str, bool, str]] = []
    settings = SettingsStore()
    checks.append(("python", sys.version_info >= (3, 11), sys.version.split()[0]))
    has_key = bool(os.environ.get("DEEPSEEK_API_KEY") or settings.data.get("DEEPSEEK_API_KEY"))
    checks.append(("api-key", has_key, "present" if has_key else "missing"))
    runs = app_runs_dir()
    try:
        runs.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=runs, prefix=".cli-doctor-") as probe:
            probe.write("ok")
        checks.append(("runs-writable", True, str(runs.resolve())))
    except OSError as exc:
        checks.append(("runs-writable", False, str(exc)))
    free = disk_free_mb(runs)
    checks.append(("disk", free > 512, f"{free} MB free"))
    default = BUILTIN_WORKFLOWS / "minimal" / "workflow.json"
    checks.append(("default-workflow", default.is_file(), str(default)))
    if api:
        ok, detail = api_balance()
        checks.append(("api-balance", ok, detail))
    if as_json:
        print(json.dumps([{"name": name, "ok": ok, "detail": detail} for name, ok, detail in checks], ensure_ascii=False, indent=2))
    else:
        for name, ok, detail in checks:
            print(f"{'PASS' if ok else 'FAIL':4} {name:18} {detail}")
    return 0 if all(item[1] for item in checks) else 1
