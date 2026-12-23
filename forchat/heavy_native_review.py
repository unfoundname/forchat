"""Bind the installed-app tools to Heavy's independent installation reviewer."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from threading import Lock

from .atomic_file import ordinary_project_directory
from .check_specs import relative_check_path
from .installed_binding import (
    bind_isolated_executor,
    load_installed_adapter,
    pin_registration,
    pinned_registration,
    registered,
)
from .installed_delivery import InstalledDelivery
from .worktree import GitWorktreeFactory

_REVIEWER = "installed_verify"
_FINAL = "final_verify"
_ALLOWED_PARENTS = ("root", "delivery_lead")
_MUTATING_TOOLS = ("freeze_installer", "verify_installed")
_TOOLS = (*_MUTATING_TOOLS, "inspect_acceptance")
_PACKAGE_ONLY_NOTE = (
    "宿主已按用户确认冻结交付范围，本轮仅出包和验包。"
    "仍须在同一已提交的整合候选上完成正式构建、测试、打包和静态验包，并保留独立代码审查与适用的功能检查。"
    "安装、首启、复启暂缓，以此冻结范围覆盖旧任务、报告及模板中的本轮安装要求。"
    "不要启动安装器或为安装验收连接远程设备，报告引用实际安装包路径、SHA-256 和验包回执。"
    "打包候选冻结后将交付报告留在运行产物里，避免报告提交改变候选身份。"
)


def native_final_parent(workflow):
    """Find the reachable parent of the combined independent reviewer."""
    entry = workflow.workers[workflow.entry]
    delivery = workflow.workers.get("delivery_lead")
    if delivery and (delivery.name == entry.name or delivery.name in entry.can_spawn) and _FINAL in delivery.can_spawn:
        return delivery.name
    final = workflow.workers.get(_FINAL)
    if final and _FINAL in entry.can_spawn and (
        (entry.required_review == _FINAL and _REVIEWER not in entry.can_spawn)
        or all(tool in final.tools for tool in _MUTATING_TOOLS)
    ):
        return workflow.entry
    return None


def is_native_reviewer(runtime, worker, *, final_parent):
    if worker is None:
        return False
    workflow = runtime.wf
    parent = runtime.workers.get(worker.parent_id)
    if parent is None:
        return False
    direct = parent.parent_id is None and parent.template == workflow.entry
    if final_parent is None:
        return direct and worker.template == _REVIEWER
    if worker.template != _FINAL or parent.template != final_parent:
        return False
    if final_parent == workflow.entry:
        return direct
    entry = runtime.workers.get(parent.parent_id)
    return entry is not None and entry.parent_id is None and entry.template == workflow.entry


def require_same_native_candidate(runtime, worker, commit=None):
    parent = runtime.workers[worker.parent_id]
    assigned = (getattr(worker, "dispatch_preflight", None) or {}).get("tool_directory") or "."
    expected = (getattr(parent, "dispatch_preflight", None) or {}).get("slice_checkout") or "."
    if assigned != expected or not relative_check_path(assigned):
        raise ValueError("终验必须在派发方指定的同一候选工作树内取证")
    if assigned == ".":
        return
    workspace = runtime.workspace.root.resolve()
    checkout = ordinary_project_directory(workspace, Path(assigned))
    if checkout is None or GitWorktreeFactory.revision(checkout) != (
        commit or GitWorktreeFactory.revision(workspace)
    ):
        raise ValueError("终验工作树与已签收安装包的整合提交不同，请先让原派发方同步候选")


def _configure_dispatch(runtime, available, *, package_only=False):
    workflow = runtime.wf
    final_parent = native_final_parent(workflow)
    if not package_only and _REVIEWER not in workflow.workers and not final_parent:
        return
    templates = dict(workflow.workers)
    parents = templates if package_only else _ALLOWED_PARENTS
    for name in parents:
        template = templates.get(name)
        if template is None or _REVIEWER not in template.can_spawn:
            continue
        if available and not final_parent and name == workflow.entry:
            note = ("本轮已登记独立 Windows 执行器。当前整合提交的 Workbench 打包与验包回执齐全后，"
                    "派 installed_verify 独立核对该安装器，并等它交回实际回执后签收。")
            if name == "root":
                note += "安装独验当轮有结果后再让 final_verify 签发综合验收。"
            templates[name] = replace(template, role=f"{template.role}\n\n{note}")
        else:
            templates[name] = replace(template, can_spawn=[child for child in template.can_spawn if child != _REVIEWER])
    if final_parent and not package_only:
        final = templates[_FINAL]
        tools = [tool for tool in final.tools if tool not in _TOOLS]
        if available:
            tools.extend(_TOOLS)
            note = ("当前已登记独立 Windows 执行器；用 freeze_installer({}) 读取当前已验包候选，"
                    "用同一 candidate 调用 verify_installed，正式用例 restart=true，实际操作并断言可见结果。"
                    "用 inspect_acceptance 核对首启、复启及各步骤，报告引用安装器哈希和实际回执。")
            final = replace(final, role=f"{final.role}\n\n{note}")
        templates[_FINAL] = replace(final, tools=tools)
    if available or package_only:
        moved_smoke = False
        for name in (workflow.entry, "workbench"):
            template = templates.get(name)
            engineering = template.owner_stages.get("owner:build", {}) if template else {}
            if "smoke" not in engineering or any(
                "smoke" in dependencies for stage, dependencies in engineering.items() if stage != "smoke"
            ):
                continue
            templates[name] = replace(template, owner_stages={
                **template.owner_stages,
                "owner:build": {stage: dependencies for stage, dependencies in engineering.items() if stage != "smoke"},
            })
            moved_smoke = True
        if available and moved_smoke:
            reviewer = _FINAL if final_parent else _REVIEWER
            note = (f"本轮原生安装和启动由独验实例 {reviewer} 执行，宿主按其正式回执签收。"
                    "owner:build 需冻结 toolchain、build、test、package、verify 和适用的 portable，验包后交接。")
            for name in (workflow.entry, "delivery_lead"):
                template = templates.get(name)
                if template is not None and note not in template.role:
                    templates[name] = replace(template, role=f"{template.role}\n\n{note}")
    if available:
        for name in (workflow.entry, "final_verify"):
            template = templates.get(name)
            if template is not None and "inspect_acceptance" not in template.tools:
                templates[name] = replace(template, tools=[*template.tools, "inspect_acceptance"])
    if package_only:
        scoped_roles = {workflow.entry, "delivery_lead", "workbench", _FINAL}
        for name, template in templates.items():
            role = f"{template.role}\n\n{_PACKAGE_ONLY_NOTE}" if name in scoped_roles else template.role
            templates[name] = replace(template, role=role, tools=[tool for tool in template.tools if tool not in _TOOLS])
        for tool in _TOOLS:
            runtime.external.pop(tool, None)
    runtime.wf = replace(workflow, workers=templates)


def attach_native_review(runtime, requirement, stage, *, package_only=False):
    """Expose an installed candidate only to the registered direct reviewer."""
    if package_only:
        _configure_dispatch(runtime, False, package_only=True)
        return
    workflow = runtime.wf
    final_parent = native_final_parent(workflow)
    if _REVIEWER not in workflow.workers and not final_parent:
        return
    if requirement is None:
        _configure_dispatch(runtime, False)
        return
    workspace = runtime.workspace.root.resolve()
    try:
        binding = registered(Path(requirement["profile"]), requirement["project_id"])
        if not binding.get("isolated_windows_executor"):
            _configure_dispatch(runtime, False)
            return
        config = Path(binding["config"])
        cfg, _, host, checked_call = load_installed_adapter(config, workspace, registration=binding)
        executor = bind_isolated_executor(cfg, host, checked_call, binding, workspace)
        marker = runtime.dir / "installed-project.json"
        if marker.exists() or marker.is_symlink():
            if pinned_registration(runtime.dir) != binding:
                raise ValueError("本轮原生复验登记已经变化")
        else:
            pin_registration(runtime.dir, binding)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        _configure_dispatch(runtime, False)
        return

    active = ContextVar("heavy_installed_reviewer", default=None)
    previous = runtime.worker_context
    lock = Lock()

    @contextmanager
    def context(worker_id):
        token = active.set(worker_id)
        try:
            with previous(worker_id) if previous else nullcontext():
                yield
        finally:
            active.reset(token)

    def authorized_actor(*, read_only=False):
        worker = runtime.workers.get(active.get())
        parent = runtime.workers.get(worker.parent_id) if worker else None
        direct = parent is not None and parent.parent_id is None and parent.template == workflow.entry
        allowed = worker and (
            is_native_reviewer(runtime, worker, final_parent=final_parent)
            or (read_only and ((not final_parent and direct and worker.template == _FINAL)
                               or (parent is None and worker.template == workflow.entry)))
        )
        if not allowed:
            raise ValueError("原生安装工具只授权给本轮独立安装验收实例")
        if registered(Path(requirement["profile"]), requirement["project_id"]) != binding:
            raise ValueError("本轮原生复验登记已经变化")
        if final_parent and worker.template == _FINAL and not read_only:
            require_same_native_candidate(runtime, worker)
        return {"worker_id": worker.id, "delivery": worker.delivery}

    def builder():
        manifest, _ = stage(runtime.dir, runtime.dir, Path(requirement["profile"]), requirement["project_id"],
                            workspace=workspace)
        return manifest

    def serialize(invoke):
        def call(raw):
            with lock:
                return invoke(raw)

        return call

    service = InstalledDelivery(runtime, builder, cfg["exe"], cfg["database"], cfg.get("app_env", {}),
                                isolated_executor=executor, review_actor=authorized_actor,
                                inspect_actor=lambda: authorized_actor(read_only=True))
    tools = service.tools()
    for name in _TOOLS:
        spec, invoke = tools[name]
        # Explicit receipt IDs and content hashes let inspection run during the next installation.
        runtime.external[name] = spec, serialize(invoke) if name in _MUTATING_TOOLS else invoke
    runtime.host_bound_tools = runtime.host_bound_tools.union(_TOOLS)
    runtime.worker_context = context
    _configure_dispatch(runtime, True)
