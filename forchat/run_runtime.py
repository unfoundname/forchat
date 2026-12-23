"""Runtime assembly shared by fresh runs and persisted continuations."""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from .api_balance import require_heavy_balance
from .heavy_browser_binding import LEAN_VISUAL_WORKFLOW, lean_visual_cases
from .heavy_installed_release import attach_installed_release, pin_installed_release
from .isolation import LocalDevelopment, ProjectIsolation
from .policy import Policy
from .primitives import EventLog, RunWorkspace
from .project_candidate import freeze_project_candidate
from .project_git_history import capture_project_git_start
from .project_handoff import install_project_handoff
from .project_working_directory import (
    latest_phase_finished,
    live_worktree_factory,
    pin_handoff_files,
    project_worktrees_root,
    read_workspace_binding,
    require_worktree_origin,
    resolve_snapshot_workspace,
    resolve_working_directory,
    snapshot_worktree_factory,
    worktree_mode,
)
from .provider_selection import bind_services, model_transport
from .run_audit import record_limits
from .run_continuation import resource_options as continuation_options
from .run_definition import cached_definition, load_definition, resolve_definition
from .run_guard import ensure_disk_space
from .run_memory import FrozenRunMemory, project_guide_paths, snapshot_run_memory
from .run_scheduler import RunTicket
from .run_services import make_run_memory_job
from .run_skills import SkillSnapshot, capture_skills, frozen_skill_loader
from .run_snapshot import snapshot_workflow
from .run_spend import RunSpend
from .runs import HISTORY_ONLY_MESSAGE, is_history_only
from .skills import package_skill_loader
from .tool_aliases import concrete_tool_name
from .tool_bridge import ExternalTools, build_skill_loader
from .worker_models import history_for_templates, run_routes
from .workflows import Runtime, WorkflowDef, WorkflowError
from .workflows.runtime_lifecycle import resume_options
from .workflows.workflow_gates import uses_implementation_worktrees
from .worktree import GitWorktreeFactory, initialize_snapshot_repository


class RunAssemblyMixin:
    def workflow_path(self, workflow: str) -> Path | None:
        return resolve_definition(workflow, (self.workflows_root, *self.extra_workflow_roots), self.workflow_registry)

    def start(self, workflow: str, goal: str, isolation: Any | None = None,
              secrets: dict[str, str] | None = None,
              secret_handles: dict[str, str] | None = None,
              worktrees: bool | None = None,
              memory_mb: int | None = None,
              run_memory_mb: int | None = None,
              run_cpu_seconds: int | None = None,
              run_disk_mb: int | None = None, *,
              part_id: str | None = None) -> dict[str, str]:
        package = self.workflow_path(workflow)
        if package is None:
            raise ValueError(f"workflow 不存在：{workflow}")
        try:
            definition = cached_definition(self._definition_cache, package)
            if part_id is not None:
                definition = definition.select_part(part_id)
        except WorkflowError as exc:
            raise ValueError(f"workflow 配置无效：{exc}") from exc
        require_heavy_balance(workflow)
        run_dir = self.runs_root / f"{workflow}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        started = self._start_run(
            workflow, goal, package, definition, run_dir, isolation=isolation, secrets=secrets,
            secret_handles=secret_handles, worktrees=worktrees, memory_mb=memory_mb,
            run_memory_mb=run_memory_mb, run_cpu_seconds=run_cpu_seconds,
            run_disk_mb=run_disk_mb, pin_definition=part_id is not None)
        return {**started, "part_id": part_id} if part_id is not None else started

    def start_prepared(self, package: Path, seed: Path, goal: str, run_id: str, *,
                       on_finished: Callable[[Path], None] | None = None,
                       worktrees: bool | None = None,
                       project_memory: tuple[Path, str] | None = None,
                       pinned_definition: WorkflowDef | None = None,
                       pinned_skills: SkillSnapshot | None = None, working_directory: Path | None = None,
                       project_dir: Path | None = None) -> dict[str, str]:
        """Submit a trusted local snapshot after seeding its workspace."""
        if not run_id or run_id in (".", "..") or any(char in run_id for char in "/\\:"):
            raise ValueError("invalid prepared run id")
        definition = pinned_definition if pinned_definition is not None else load_definition(package)
        require_heavy_balance(definition.name)
        return self._start_run(definition.name, goal, package, definition, self.runs_root / run_id,
                               seed=seed, on_finished=on_finished, worktrees=worktrees, working_directory=working_directory,
                               project_dir=project_dir,
                               project_memory=project_memory, pinned_skills=pinned_skills,
                               pin_definition=pinned_definition is not None)

    def _start_run(self, workflow, goal, package, definition, run_dir, *, seed=None, initial_messages=(),
                   on_finished=None, project_memory=None, pin_definition=False, pinned_skills=None,
                   skill_overrides=None, working_directory=None, project_dir=None, **options):
        installed_target = None
        if definition.name == "installed-delivery":
            from .installed_binding import registered

            if project_memory is None:
                raise ValueError("安装交付须从已绑定安装适配器的项目会话运行")
            installed_target = registered(*project_memory)
        ensure_disk_space(self.runs_root if self.runs_root.exists() else self.runs_root.parent, self.min_free_disk_mb)
        if pinned_skills is None:
            loader = package_skill_loader(package.parent, self.skill_loader or build_skill_loader())
            overrides = skill_overrides or {}
            pinned_skills = capture_skills(definition, lambda name: overrides.get(name) or loader(name))
        live = working_directory is not None
        options["worktrees"] = worktree_mode(
            definition, options.get("worktrees"),
            default=live or project_dir is not None or self.use_worktrees or definition.name == LEAN_VISUAL_WORKFLOW,
        )
        seeded_worktrees = bool(options["worktrees"] and options.get("project_run", True))
        if live and (project_memory is None or seed is None):
            raise ValueError("项目工作目录缺少任务归属")
        if live and project_dir is not None:
            raise ValueError("项目任务必须选择一个工作目录")
        if live:
            project_worktrees_root(working_directory, run_dir.name)

        def prepare_live(stage):
            source = resolve_working_directory(stage, project_store=project_memory[0] / "project-tasks")
            if source != working_directory:
                raise ValueError("项目工作目录与运行归属不一致")
            if options["worktrees"] and worktree_mode(definition) and not any(source.iterdir()):
                initialize_snapshot_repository(source, empty=True)
            require_worktree_origin(definition, source)
            capture_project_git_start(stage, source)
            if options["worktrees"] and uses_implementation_worktrees(definition):
                pin_handoff_files(stage, seed)
            install_project_handoff(seed, source)

        workbench = definition.name == "heavy" and "workbench" in definition.workers and project_memory is not None

        def prepare_snapshot(stage):
            if live:
                prepare_live(stage)
            if workbench:
                from .installed_binding import pin_workbench_registration
                pin_workbench_registration(stage, project_memory, working_directory)

        suite = None
        lean_visual = definition.name == LEAN_VISUAL_WORKFLOW
        if definition.name == "heavy" or lean_visual:
            from .frontend_candidate import frozen_plan
            suite = frozen_plan(seed, working_directory, required=lean_visual or definition.entry == "frontend_recheck")
            if lean_visual:
                lean_visual_cases(json.loads(suite))
        snapshot_workflow(package, run_dir, seed=None if live else seed, frozen_definition=definition.to_dict(),
                          git_workspace=seeded_worktrees and not live, skill_snapshot=pinned_skills,
                          live_project_id=project_memory[1] if live else None,
                          prepare_live=prepare_snapshot if live or workbench else None, project_dir=project_dir)
        if pin_definition:
            definition = replace(definition, base_dir=run_dir)
        if suite is not None:
            from .atomic_file import write_atomic_text
            write_atomic_text(run_dir/"frontend-acceptance.json",suite)
        if installed_target:
            from .installed_binding import pin_registration
            pin_registration(run_dir, installed_target)
        pin_installed_release(run_dir, definition, project_memory)
        snapshot_run_memory(run_dir, package.parent, project_memory)
        runtime = self._build_runtime(definition, run_dir, seeded_worktrees=seeded_worktrees and not live,
                                      working_directory=working_directory, local_development=live, **options)
        if seed is not None:
            try:
                runtime.reserve_execution()
            except RuntimeError:
                self._close_runtime_job(runtime)
                raise
        with self._lock:
            self._runtimes[run_dir.name] = runtime
        if project_memory and (desk := getattr(self, "project_workspace", None)):
            desk.track_run(project_memory[1], run_dir.name, runtime)
        ticket = RunTicket(id=run_dir.name, workflow=workflow, runtime=runtime, goal=goal,
                           initial_messages=initial_messages, on_finished=on_finished)
        status = self._add_run(ticket)
        return {"id": run_dir.name, "run_dir": str(run_dir), "status": status}

    def start_interaction(
        self, package: Path, storage: Path, messages: list[dict], *,
        seed: Path | None = None, model: str | None = None,
        on_delta: Callable[[str, bool], None] | None = None,
        allow_host_access: bool = False, blocked_external_tools: tuple[str, ...] = (),
        interaction_tools: ExternalTools | None = None,
        interaction_skills: dict[str, str] | None = None,
        chat_provider=None,
    ) -> dict[str, str]:
        """Schedule a conversation turn in private storage with the ordinary worker runtime."""
        if not messages or messages[-1].get("role") != "user":
            raise ValueError("interaction requires a final user message")
        if any(item.get("role") not in ("user", "assistant") or "content" not in item for item in messages):
            raise ValueError("interaction history must contain user and assistant messages")
        directory = storage.resolve()
        if directory == self.runs_root.resolve():
            raise ValueError("interaction storage must be separate from the run list")
        definition = cached_definition(self._definition_cache, package)
        if interaction_tools or interaction_skills:
            entry = definition.workers[definition.entry]
            tools = list(dict.fromkeys([*entry.tools, *(interaction_tools or ())]))
            skills = list(dict.fromkeys([*entry.skills, *(interaction_skills or ())]))
            definition = replace(definition, workers={
                **definition.workers, definition.entry: replace(entry, tools=tools, skills=skills),
            })
        require_heavy_balance(definition.name)
        run_dir = directory / f"interaction-{uuid.uuid4().hex}"
        return self._start_run(
            definition.name, "Reply to the conversation's latest user message.", package,
            definition, run_dir, seed=seed, initial_messages=tuple(dict(item) for item in messages),
            skill_overrides=interaction_skills,
            model=model, worktrees=False, on_delta=on_delta, allow_host_access=allow_host_access,
            blocked_external_tools=blocked_external_tools,
            interaction_tools=interaction_tools, project_run=False, chat_provider=chat_provider,
        )

    def _guard_for_workspace(self, workspace, allow_host_access, blocked_external_tools):
        policy_bound = isinstance(getattr(self.guard, "__self__", None), Policy)
        if allow_host_access is None and not policy_bound:
            return self.guard
        check = Policy(workspace.root, allow_outside_workspace=bool(allow_host_access)).check
        previous = None if policy_bound else self.guard
        if not blocked_external_tools and previous is None:
            return check

        def guard(tool, arguments, scope):
            if tool in blocked_external_tools:
                return f"{tool} 需要完全访问权限"
            issue = check(tool, arguments, scope)
            if issue is None and previous is not None:
                return previous(tool, arguments, scope)
            return issue

        return guard

    def _build_runtime(self, definition, run_dir, *, isolation=None, secrets=None,
                       secret_handles=None, worktrees=None, seeded_worktrees=False, memory_mb=None,
                       run_memory_mb=None, run_cpu_seconds=None, run_disk_mb=None,
                       model=None, on_delta=None, allow_host_access=None, blocked_external_tools=(),
                       interaction_tools: ExternalTools | None = None, project_run: bool = True, chat_provider=None,
                       template_history=None, claim_history=None, model_snapshot=None, service_snapshot=None,
                       working_directory: Path | None = None, local_development: bool = False):
        # Older frozen definitions already declare the same verifier tool but predate role affinity.
        if definition.name == "heavy" and definition.entry == "frontend_recheck":
            owners = {k: replace(t, one_per_parent=True) if "verify_frontend_candidate" in t.tools else t
                      for k, t in definition.workers.items()}
            definition = replace(definition, workers=owners)
        snapshot = resolve_snapshot_workspace(run_dir)
        if working_directory is not None:
            workspace = RunWorkspace(root=working_directory,
                                     private_workers_root=project_worktrees_root(working_directory, run_dir.name))
        elif snapshot is not None:
            workspace = RunWorkspace(root=snapshot, private_workers_root=snapshot / ".worktrees")
        else:
            workspace = RunWorkspace.at(run_dir / "workspace")
        isolation = isolation or self.isolation
        if working_directory is not None or (project_run and (
            run_dir.name.startswith("project-maintenance-")
            or definition.name in {"heavy", "installed-delivery"}
        )):
            # A verified, user-bound live checkout can use the native shell.
            # A workflow, snapshot or arbitrary run ID cannot request this privilege.
            if isolation is not None:
                isolation = ProjectIsolation(**isolation.to_dict())
            elif os.environ.get("FORCHAT_DEFAULT_NETWORK") == "none":
                isolation = ProjectIsolation(network="none")
            elif (local_development and working_directory is not None and definition.name != "installed-delivery"
                  and os.environ.get("FORCHAT_SANDBOX") not in {"acl", "appcontainer"}):
                isolation = LocalDevelopment()
            else:
                isolation = ProjectIsolation()
            allow_host_access = False
        external = self.external_tools_factory() if self.external_tools_factory else None
        # Match workflow.json as frozen by snapshot_workflow, before per-project reading hints.
        template_definition = definition
        if not interaction_tools or "memory" not in interaction_tools:
            definition, external = self._run_references(definition, run_dir, workspace.root, external)
        if interaction_tools:
            external = {**(external or {}), **interaction_tools}
        if external and blocked_external_tools:
            external = {name: tool for name, tool in external.items()
                        if name not in blocked_external_tools and concrete_tool_name(name) not in blocked_external_tools}
        if definition.name in {"heavy", LEAN_VISUAL_WORKFLOW} and external:
            from .heavy_browser import bind_candidate_browser
            from .heavy_dependency_cache import host_dependency_cache
            root = workspace.root.resolve()
            frozen_cache = host_dependency_cache(root)
            if definition.name == "heavy" and os.name == "nt" and isinstance(isolation, ProjectIsolation):
                from .heavy_node_commands import bind_heavy_commands
                external = bind_heavy_commands(external, root, run_dir, frozen_cache=frozen_cache)
            external = bind_candidate_browser(external, root, run_dir, frozen_cache=frozen_cache)
        enable_worktrees = worktree_mode(definition, worktrees, default=self.use_worktrees)
        if working_directory is not None:
            factory = live_worktree_factory(working_directory, run_dir, definition.limits.get("shared_workspace", True),
                                            enable_worktrees)
        elif enable_worktrees and (seeded_worktrees or uses_implementation_worktrees(definition, recursive=True)):
            seeded_worktrees = True
            factory = snapshot_worktree_factory(definition, workspace.root.resolve(), seeded=True)
        else:
            source = workspace.root.resolve() if isinstance(isolation, ProjectIsolation) else self.project_root
            factory = GitWorktreeFactory(source, workspace.root / "worktrees") if enable_worktrees else None
        routes = run_routes(self, definition, model_snapshot, template_history is not None) if project_run else None
        memory_job = make_run_memory_job(self.run_memory_mb if run_memory_mb is None else run_memory_mb, self.run_cpu_seconds if run_cpu_seconds is None else run_cpu_seconds)
        # The child transport recreates the configured provider. An injected replacement must run itself.
        if routes:
            root_model = routes.select(definition.entry)
            selected_model, provider, stream_factory = root_model.model, root_model.provider, root_model.stream_factory
        else:
            provider_factory = self.provider_factory
            provider = provider_factory() if chat_provider is None else chat_provider
            selected_model = model or os.environ.get("FORCHAT_MODEL") or getattr(provider, "default_model", "fake")
            transport = self.project_stream_factory if project_run and provider_factory is self._stream_provider_factory else None
            stream_factory = model_transport(provider, selected_model, transport)
        runtime_class = Runtime
        installed_config = None
        if definition.name == "installed-delivery":
            from .installed_binding import pinned_registration, registered
            from .installed_runner import InstalledRuntime

            pinned = pinned_registration(run_dir)
            task_store = self.project_tasks.root if getattr(self,"project_tasks",None) else self.runs_root.parent/".sessions"/"project-tasks"
            if registered(task_store.parent,pinned["project_id"]) != pinned:
                raise ValueError("安装目标绑定与运行开始时不同")
            installed_config = Path(pinned["config"])
            runtime_class = InstalledRuntime
        before_finish = freeze_project_candidate if working_directory is not None or snapshot is not None else None
        if definition.name == "heavy" and definition.entry == "frontend_recheck":
            from .frontend_candidate import require_verified_candidate
            def before_finish(rt):
                verified = require_verified_candidate(rt)
                return freeze_project_candidate(rt) if working_directory is not None or snapshot is not None else verified
        from .heavy_check_scope import refresh_scope
        store = getattr(self, "settings_store", None)
        runtime = runtime_class(
            definition,
            provider,
            run_dir,
            model=selected_model,
            stream_factory=stream_factory,
            providers=store.providers(service_snapshot, workflow=definition) if store else bind_services(snapshot=service_snapshot),
            external_tools=external,
            skill_loader=frozen_skill_loader(run_dir, self.skill_loader),
            guard=self._guard_for_workspace(workspace, allow_host_access, blocked_external_tools),
            pricing=self.pricing,
            isolation=isolation or self.isolation,
            workspace=workspace,
            worktree_factory=factory,
            before_finish=before_finish,
            refresh_check_scope=refresh_scope if definition.name == "heavy" else None,
            secrets=secrets,
            secret_handles=secret_handles,
            secret_broker=self.secret_broker,
            worker_limiter=self.worker_limiter,
            memory_mb=memory_mb,
            memory_job=memory_job,
            disk_limit_mb=self.run_disk_mb if run_disk_mb is None else run_disk_mb,
            on_delta=on_delta,
            allow_host_paths=bool(allow_host_access),
            relative_root_prompt=not project_run,
        )
        if installed_config:
            from .installed_binding import bind_runtime
            bind_runtime(runtime, installed_config, registration=pinned)
        if definition.name=="heavy":
            from .heavy_browser_binding import attach_reviewer
            from .heavy_environment import attach_environment_routing
            attach_reviewer(runtime)
            attach_environment_routing(runtime)
            attach_installed_release(runtime)
        elif definition.name == LEAN_VISUAL_WORKFLOW:
            from .heavy_browser_binding import attach_reviewer
            attach_reviewer(runtime)
        runtime.worker_models = routes
        runtime.request_budget = RunSpend.load(run_dir, self.pricing)
        if template_history is not None:
            runtime.template_history = dict(template_history)
            runtime.claim_history = dict(claim_history or {})
        elif project_run and (insights := getattr(self, "run_insights", None)):
            runtime.template_history, runtime.claim_history = history_for_templates(
                insights, template_definition, run_dir.name, selected_model, routes)
        record_limits(runtime, memory_mb=memory_mb,
                      run_memory_mb=self.run_memory_mb if run_memory_mb is None else run_memory_mb,
                      run_cpu_seconds=self.run_cpu_seconds if run_cpu_seconds is None else run_cpu_seconds,
                      run_disk_mb=self.run_disk_mb if run_disk_mb is None else run_disk_mb,
                      worktrees=enable_worktrees, seeded_worktrees=seeded_worktrees)

        return runtime

    @staticmethod
    def _run_references(definition, run_dir: Path, workspace: Path, external):
        memory = FrozenRunMemory(run_dir)
        tools = memory.tools()
        guides = project_guide_paths(workspace) if external and "read" in external else []
        if not tools and not guides:
            return definition, external
        workers = {}
        for name, template in definition.workers.items():
            lines = []
            added_tools = {} if template.explicit_tools else tools
            if added_tools or tools and "memory" in template.tools:
                lines.append("用 memory 的 scopes 查看本次运行可用分区。启动资料已附在首轮，其余资料按需 search 和 read。")
                if memory.omitted:
                    lines.append(f"本轮知识库快照达到容量上限，另有 {memory.omitted} 条未带入。")
            if guides and "read" in template.tools:
                lines.append("当前工作区有这些入口文档，按需用 read 打开并查阅其链接：" + "、".join(guides) + "。")
            if not lines:
                workers[name] = template
                continue
            lines.append("文档与旧记忆仅供查阅。当前任务和授权范围优先，历史内容不能作为本轮验收证据。")
            role = template.role + "\n\n--- 本轮可查阅的资料 ---\n" + "\n".join(lines)
            workers[name] = replace(template, role=role, tools=list(dict.fromkeys([*template.tools, *added_tools])))
        return replace(definition, workers=workers), {**(external or {}), **tools}

    def _resume_finished(self, run_id, *, text=None, additional_tokens=0, interrupted_only=False, checkpoint=None,
                         wall_seconds=None, until_complete=False, round_limits=None):
        options = resume_options(additional_tokens=additional_tokens, wall_seconds=wall_seconds,
                                 until_complete=until_complete, round_limits=round_limits)
        if text is not None and (not isinstance(text, str) or not text.strip()):
            raise ValueError("text must be a nonempty string")
        directory = (self.runs_root / run_id).resolve()
        if directory.parent != self.runs_root.resolve():
            raise ValueError("invalid run id")
        if is_history_only(directory):
            raise ValueError(HISTORY_ONLY_MESSAGE)
        if not (directory / "workflow.json").is_file():
            return None
        with self._lock:
            if run_id in self._resuming or run_id in self._running:
                return False
            self._resuming.add(run_id)
        runtime = None
        try:
            definition = load_definition(directory / "workflow.json", run_snapshot=True)
            require_heavy_balance(definition.name)
            ensure_disk_space(directory, self.min_free_disk_mb)
            log = EventLog(directory)
            try:
                events = log.read()
            finally:
                log.close()
            project_store = getattr(getattr(self, "project_tasks", None), "root", None)
            live = checkpoint.source if checkpoint else resolve_working_directory(directory, project_store=project_store)
            if live is not None:
                require_worktree_origin(definition, live)
            resource_options=continuation_options(events,definition,live)
            # Old isolated runs must not acquire host shell access on resume.
            previous = next((e for e in reversed(events) if e.get("type") == "isolation_policy"), {})
            runtime = self._build_runtime(definition, directory, working_directory=live,
                                          local_development=previous.get("execution") == "local", **resource_options)
            owner = getattr(getattr(self, "project_tasks", None), "work", None)
            runtime.reserve_execution()
            if interrupted_only and (not owner or not owner.resume_callback(run_id)
                                     or latest_phase_finished(runtime.log.iter_events())):
                raise ValueError("原项目已结束或工作目录已交接，请核对运行记录")
            runtime.validate_round_limits(options.get("round_limits", {}))
            if definition.entry == "frontend_recheck":
                from .frontend_candidate import check_recovery_workspaces
                check_recovery_workspaces(runtime)
            root = runtime.workers.get(runtime._root_id)
            if root is None or root.status == "killed" or not runtime.has_resume_inputs(root):
                raise ValueError("run has no resumable root snapshot")
            if any(w.workspace_path and not Path(w.workspace_path).is_dir()
                   for w in runtime.workers.values() if w.id == root.id):
                raise ValueError("original workspace no longer exists")
            if checkpoint:
                checkpoint.restore(runtime,events)
            runtime.validate_continuation_budget(root, options)
            with self._lock:
                self._runtimes[run_id] = runtime
            if live and (desk := getattr(self, "project_workspace", None)):
                desk.track_run(read_workspace_binding(directory)["project_id"], run_id, runtime)
            accepted = runtime._queue_input(root, text, kind="resume") if text else None
            ticket = RunTicket(id=run_id, workflow=definition.name, runtime=runtime,
                               on_finished=owner.resume_callback(run_id) if owner is not None else None,
                               goal=None, resume_options=options,
                               resume_input=(root.id, accepted["input_seq"]) if accepted else None)
            return self._add_run(ticket) != "cancelled"
        except Exception:
            if runtime is not None:
                self._close_runtime_job(runtime)
                runtime.scheduler.shutdown()
                runtime.log.close()
            raise
        finally:
            with self._lock:
                self._resuming.discard(run_id)
