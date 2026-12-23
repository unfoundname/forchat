"""子进程 worker 入口：`python -m forchat.worker_proc`。

父进程通过 stdin 传一行 JSON（workflow + worker 描述 + run_dir），子进程跑**同一个**
`Runtime._run_worker` 循环（事件写回共享 run 目录，带跨进程文件锁），结束后把结果写到
`workers/<id>.result.json`，父进程据此更新内存状态。

这层解决的是"同进程里的纯 Python 死循环杀不掉"：父进程 stop 时直接 kill 这个进程。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    raw = sys.stdin.readline()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"bad payload: {exc}", file=sys.stderr)
        return 2

    # Worker payloads are fully resolved workflow snapshots. Other templates were
    # validated by the coordinator and cannot execute in this leaf process.
    from .tool_bridge import cli_tools

    specs = payload["workflow"]["workers"]
    active = set(specs[payload["worker"]["template"]].get("tools", []))
    servers = {name.split("__", 2)[1] for name in active if name.startswith("mcp__")}
    dormant_mcp = {name for spec in specs.values() for name in spec.get("tools", [])
                   if name.startswith("mcp__") and name not in active}
    with cli_tools(mcp_servers=servers) as tools:
        return _execute(payload, tools, dormant_mcp, local=sys.argv[1:] == ["--local-development"])


def _execute(payload: dict, tools: dict, dormant_mcp: set[str], *, local=False) -> int:
    from .policy import Policy
    from .primitives import RunWorkspace
    from .primitives.environment import LocalDevelopment, ProjectIsolation
    from .primitives.types import WorkerInstance
    from .primitives.workspace import worker_root
    from .provider_selection import model_binding, model_transport
    from .providers.fake import FakeProvider
    from .settings_store import SettingsStore
    from .tool_bridge import build_skill_loader
    from .workflows import Runtime, WorkflowDef
    from .worktree import GitWorktreeFactory

    workflow = WorkflowDef.from_dict(
        payload["workflow"],
        base_dir=Path(payload.get("base_dir") or Path.cwd()),
        known_tools=set(tools) | dormant_mcp,
    )
    settings = SettingsStore()
    script_path = os.environ.get("FORCHAT_CHILD_SCRIPT")
    if script_path:
        script = json.loads(Path(script_path).read_text(encoding="utf-8"))
        provider = FakeProvider(
            script, delay=float(os.environ.get("FORCHAT_CHILD_DELAY", "0"))
        )
    elif selection := payload.get("worker_route"):
        from .worker_models import bind_model, public_routes

        data = settings.data
        if selection["key"] not in public_routes(data)["allowed"]:
            raise ValueError("执行机未启用指定的 Worker 模型。")
        selected = bind_model(data, selection["key"], fingerprint=selection["origin"])
        if selected.model != payload.get("model"):
            raise ValueError("Worker 模型与运行绑定不一致。")
        provider = selected.provider
    else:
        provider = model_binding(attempts=1)

    info = payload["worker"]
    worker = WorkerInstance(
        id=str(info["id"]),
        template=str(info["template"]),
        task=str(info.get("task", "")),
        parent_id=info.get("parent_id"),
        depth=int(info.get("depth", 0)),
        scope=list(info.get("scope") or []),
        facts_owner=str(info.get("facts_owner") or ""),
    )
    worker.restore_execution_state(info)
    if "run_memory_sha256" in payload and "memory" in workflow.workers[worker.template].tools:
        from .run_memory import FrozenRunMemory

        frozen = FrozenRunMemory(Path(payload["run_dir"]))
        tools = {**tools, **frozen.tools(expected_digest=payload["run_memory_sha256"] or "")}
    policy_type = LocalDevelopment if local else ProjectIsolation
    isolation = policy_type.from_dict(payload["project_isolation"]) if "project_isolation" in payload else None
    if workflow.name == "heavy":
        from .heavy_browser import bind_candidate_browser
        from .heavy_dependency_cache import host_dependency_cache
        run_dir = Path(payload["run_dir"])
        binding = payload.get("worktree_binding") or {}
        project = Path(binding.get("repo") or worker.workspace_path or run_dir/"workspace")
        frozen_cache = host_dependency_cache(project)
        tools = bind_candidate_browser(tools, project, run_dir, frozen_cache=frozen_cache)
        if os.name == "nt" and worker.workspace_path and not isinstance(isolation, LocalDevelopment):
            from .heavy_node_commands import bind_heavy_commands
            tools = bind_heavy_commands(tools, Path(worker.workspace_path).resolve(), run_dir, frozen_cache=frozen_cache)
    binding = payload.get("worktree_binding")
    if "skill_bodies" in payload:
        skill_loader = payload["skill_bodies"].get
    else:
        # Leases created before skill bodies were included can still be replayed.
        from .run_skills import frozen_skill_loader

        skill_loader = frozen_skill_loader(Path(payload["run_dir"]), build_skill_loader())
    from .heavy_check_scope import refresh_scope
    from .pricing import Pricing
    runtime = Runtime(
        workflow,
        provider,
        payload["run_dir"],
        model=payload.get("model", "fake"),
        pricing=Pricing.load() if payload.get("worker_route") else None,
        providers=settings.providers(payload.get("service_providers"), workflow=workflow),
        stream_factory=model_transport(provider, payload.get("model","fake")),
        workspace=RunWorkspace(root=Path(worker.workspace_path)) if worker.workspace_path else None,
        worktree_factory=GitWorktreeFactory(Path(binding["repo"]), Path(binding["target_root"])) if binding else None,
        refresh_check_scope=refresh_scope if workflow.name == "heavy" else None,
        external_tools=tools,
        skill_loader=skill_loader,
        guard=Policy(worker_root(worker)).check,
        isolation=isolation,
        facts_dir=payload.get("facts_dir") or None,
        restore=False,
    )
    runtime.hooks_enabled = False
    runtime.workers[worker.id] = worker
    if workflow.name=="heavy":
        from .heavy_browser_binding import attach_reviewer
        attach_reviewer(runtime)
    runtime.total_tokens = int(payload.get("total_tokens") or 0)
    runtime.run_deadline = payload.get("run_deadline")
    round_limits = payload.get("round_limits") or {}
    runtime.validate_round_limits(round_limits)
    runtime._round_limits.update(round_limits)

    try:
        runtime._run_worker(worker, resume=payload.get("resume"), run_hooks=False)
    except BaseException as exc:                     # noqa: BLE001
        worker.status = "failed"
        worker.report = None
        print(f"worker crashed: {type(exc).__name__}: {exc}", file=sys.stderr)

    report = worker.report.to_dict() if worker.report else {}
    result = {
        "worker_id": worker.id,
        "status": worker.status,
        "report": report,
        "tokens": worker.budget.spent_tokens,
        "cost_usd": report.get("cost_usd"),
        "execution": worker.execution_state(),
        "delivery": worker.delivery,
    }
    if worker.check_receipt is not None and worker.check_receipt.current():
        result["check_receipt"] = worker.check_receipt.state()
    out = Path(payload.get("result_path")
               or Path(payload["run_dir"]) / "workers" / f"{worker.id}.result.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
