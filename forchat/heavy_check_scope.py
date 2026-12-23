"""Reconcile a Heavy slice's frozen paths with a committed layout change on integration."""
import ast
import json
import re
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError

from .atomic_file import write_atomic_text
from .check_specs import check_key
from .primitives.check_receipt import check_scope_cases, scope_baseline
from .workflows.check_binding import bind_updated_scope
from .workflows.dispatch_paths import registered_slice
from .workflows.page_check_routing import page_case_owner, selects_page_owner
from .worktree import git_at


def query(tree, *args):
    try:
        result = git_at(tree, *args, timeout=30)
    except SubprocessError as exc:
        raise ValueError(f"无法核对验收基准：{exc}") from exc
    if result.returncode:
        raise ValueError(result.stderr or "无法核对工作树的 Git 版本")
    return result.stdout


def _package_move(root, base, approved):
    changes = query(root,"diff","--name-status","-z","--find-renames",base,approved).split("\0")
    exact, prefixes, deleted = {}, {}, set()
    cursor = 0
    while cursor < len(changes) and changes[cursor]:
        kind, old = changes[cursor:cursor+2]
        cursor += 2
        if kind == "D":
            deleted.add(old)
        if not kind.startswith("R"):
            continue
        new = changes[cursor]
        cursor += 1
        exact[old] = new
        if Path(old).name=="package.json" and Path(old).parent!=Path(new).parent:
            deleted.add(old)
        a,b = Path(old),Path(new)
        while a.name and a.name==b.name:
            a,b=a.parent,b.parent
        if a != Path(".") and a != b:
            prefixes.setdefault(a,set()).add(b)
    # Extrapolate only under a removed package; unrelated file renames do not move a whole directory.
    packages = [Path(p).parent for p in deleted if Path(p).name=="package.json"]
    rules = sorted(((a,bs) for a,bs in prefixes.items() if any(a.is_relative_to(pkg) for pkg in packages)),
                   key=lambda pair:-len(pair[0].parts))
    if not rules:
        return None
    def remap(name):
        if name in exact:
            return exact[name]
        path=Path(name)
        for source,targets in rules:
            if path.is_relative_to(source):
                if len(targets)!=1:
                    raise ValueError(f"提交中 {source} 有多个迁移目标，须由统筹确认 {path} 的新归属")
                return (next(iter(targets))/path.relative_to(source)).as_posix()
        return name
    return remap


def moved_paths(root, base, approved):
    # Net diffs lose rename evidence once an implementation has been substantially rewritten.
    commits=query(root,"rev-list","--reverse","--ancestry-path",f"{base}..{approved}","--",
                  "pnpm-workspace.yaml").splitlines()
    transforms=[]
    for commit in commits:
        transform=_package_move(root,commit+"^",commit)
        if transform:
            transforms.append(transform)
    if not transforms:
        return _package_move(root,base,approved)
    def remap(name):
        for transform in transforms:
            name=transform(name)
        return name
    return remap


def remap_scope(scope, checkout, remap):
    tree=Path(checkout)
    def path(name):
        if not Path(name).is_relative_to(tree):
            return name
        local=Path(name).relative_to(tree).as_posix()
        return (tree/remap(local)).as_posix()
    return {**scope, "checks":[{**c,**({"cwd":path(c["cwd"])} if "cwd" in c else {}), "script":path(c["script"])} for c in scope["checks"]],
            **{field:[path(p) for p in scope[field]] for field in ("candidate_files","baseline_files") if field in scope}}


def integrated_check(check, cases, *, frontend):
    name = check.get("name") or check["script"]
    owners = next((case.get("owners") or [] for case in cases if case["name"] == name), [])
    return len(set(owners)) > 1 or (frontend and bool(re.search(
        r"(?:^|[-_/])(ipc|preload)(?:$|[-_.])", name + "/" + Path(check["script"]).stem, re.I)))


def with_check_helpers(project, scope):
    """Include sibling imports and file-based Python wrappers in the frozen baseline."""
    pending = [project/c["script"] for c in scope["checks"]]
    visited = set(pending)
    helpers = []
    while pending:
        file = pending.pop()
        if not file.is_file() or file.resolve()!=file.absolute():
            raise ValueError(f"检查入口不可读或经过链接：{file.name}")
        try:
            syntax=ast.parse(file.read_text("utf-8-sig"),filename=str(file))
        except (SyntaxError,UnicodeError) as exc:
            raise ValueError(f"冻结的检查脚本不能解析：{file.name}") from exc
        for node in ast.walk(syntax):
            names=[]
            if isinstance(node,ast.ImportFrom) and node.module:
                names=[node.module.split(".")[0]+".py"]
            elif isinstance(node,ast.Import):
                names=[alias.name.split(".")[0]+".py" for alias in node.names]
            elif isinstance(node,ast.Constant) and isinstance(node.value,str) and re.fullmatch(r"[\w.-]+\.py",node.value):
                names=[node.value]
            for name in names:
                sibling=file.with_name(name)
                if sibling not in visited and sibling.is_file():
                    visited.add(sibling)
                    pending.append(sibling)
                    helpers.append(sibling.relative_to(project).as_posix())
    return {**scope,"baseline_files":list(dict.fromkeys([*scope.get("baseline_files",[]),*helpers]))}


def save(runtime, worker, scope, cases, reason, updates=None, *, expected_baseline=None):
    scope=with_check_helpers(runtime.workspace.root,scope)
    prior=worker.check_scope or {}
    scoped_keys={check_key(c) for c in prior.get("checks",[])}
    extra=[c for c in (worker.dispatch_preflight or {}).get("checks",[]) if check_key(c) not in scoped_keys]
    bind_updated_scope(runtime,worker,runtime.workspace.root,scope,cases,
                       expected_baseline=expected_baseline, reason=reason,
                       binding_updates={"checks":[*scope["checks"],*extra],**(updates or {})})


def route_integration(runtime,worker):
    frontend = worker.template=="frontend_part"
    if worker.template not in ("frontend_part","backend_lead") or not worker.check_scope:
        return
    pre=worker.dispatch_preflight or {}
    tree=pre.get("slice_checkout")
    if not tree or pre.get("cross_checks_routed"):
        return
    scope=worker.check_scope
    cases=pre.get("acceptance_cases",[])
    mixed=[c for c in scope["checks"] if Path(c["script"]).stem=="run_tests_app"
           and re.search("renderer|frontend" if frontend else "backend",c.get("name",""),re.I)]
    legacy_bridge = {"run_ipc_main", "run_ipc_renderer", "check_ipc_surface"}
    routed=[c for c in scope["checks"] if integrated_check(c,cases,frontend=frontend)
            or Path(c["script"]).stem in legacy_bridge or c in mixed]
    if not routed:
        return
    frozen=pre.get("check_scope_baseline")
    if frozen and scope_baseline(runtime.workspace.root,scope)!=frozen:
        raise ValueError("原切片基准已变化，不能借跨端派工重签基准")
    root_worker=runtime.workers[runtime._root_id]
    local=[c for c in scope["checks"] if c not in routed]
    for check in routed:
        mode = ("renderer" if frontend else "backend") if check in mixed else (
            "renderer-isolation" if Path(check["script"]).stem=="run_ipc_renderer" else None)
        if mode is None:
            continue
        code=(Path(__file__).parent/"check_assets/node_integration.py.in").read_text("utf8")
        rel=Path(tree)/".forchat-sandbox-tmp"/("renderer-tests-"+sha256(code.encode()).hexdigest()[:16]+".py")
        target=runtime.workspace.root/rel
        if target.resolve()!=target.absolute():
            raise ValueError("本地测试入口越界")
        target.parent.mkdir(exist_ok=True,parents=True)
        if target.exists():
            if target.read_text("utf8")!=code:
                raise ValueError("已有的前端检查适配器与宿主版本不一致")
        else:
            write_atomic_text(target,code)
        expected=next((c["expected"] for c in cases if c["name"]==check.get("name")),"")
        minimum=re.search(r"(?:测试数|总数|用例数|passing tests)\s*(?:≥|>=)\s*(\d+)",expected,re.I)
        arguments=[mode,str(max(1,int(minimum[1])) if minimum else 1)] if mode in ("renderer","backend") else [mode]
        local.append({**check,"script":rel.as_posix(),"args":arguments})
    if not local:
        raise ValueError("切片缺少本地功能检查；请保留本地用例并将跨端入口交给主控")
    names={c.get("name") or c["script"] for c in routed}
    local_names={c.get("name") or c["script"] for c in local}
    root_scope=deepcopy(root_worker.check_scope or {"checks":[],"candidate_files":[],"baseline_files":[]})
    root_cases=list(check_scope_cases(root_worker.dispatch_preflight or {}))
    prior=(root_worker.dispatch_preflight or {}).get("check_scope_baseline")
    if prior and scope_baseline(runtime.workspace.root,root_scope)!=prior:
        raise ValueError("统筹基准已变化，不能覆盖原绑定")
    for c in routed:
        relocated={**c,"script":Path(c["script"]).relative_to(tree).as_posix(),
                   "cwd":Path(c.get("cwd",tree)).relative_to(tree).as_posix()}
        if Path(relocated["script"]).stem in legacy_bridge:
            entire=Path(relocated["script"]).with_name("check_ipc_behavior.py")
            if not (runtime.workspace.root/entire).is_file():
                raise ValueError("请统筹先提交 checks/check_ipc_behavior.py，用真实调用、订阅、取消验证整合 IPC。")
            relocated={**relocated,"script":entire.as_posix()}
        if any(old.get("name")==relocated.get("name") and check_key(old)!=check_key(relocated) for old in root_scope["checks"]):
            raise ValueError("统筹已有不同的同名检查")
        if not any(check_key(old)==check_key(relocated) for old in root_scope["checks"]):
            root_scope["checks"].append(relocated)
    for field in ("candidate_files","baseline_files"):
        root_scope[field]=list(dict.fromkeys([*root_scope.get(field,[]),
                     *(Path(p).relative_to(tree).as_posix() if Path(p).is_relative_to(tree) else p
                       for p in scope.get(field,[]))]))
    for c in cases:
        if c["name"] in names and c not in root_cases:
            root_cases.append(c)
    with runtime._lock:
        save(runtime,root_worker,root_scope,root_cases,"cross_component",{"integration_base":pre["slice_base"]})
        save(runtime,worker,{**scope,"checks":local},[c for c in cases if c["name"] not in names or c["name"] in local_names],
             "local_only",{"cross_checks_routed":True})
        runtime._queue_input(root_worker, "宿主已将跨组件检查绑定到整合工作树。合并相关前后端候选后用 run_checks({}) 验收：" +
                             "、".join(sorted(names)), sender=worker.id)


def refresh_scope(runtime,worker,*,signoff=False,replacement=False,rebind_from=None):
    if rebind_from is not None:
        return rebind_child_scope(runtime, worker, *rebind_from)
    if runtime.wf.name!="heavy":
        return
    if replacement:
        from .heavy_browser_binding import reviewer_replacement_binding
        return reviewer_replacement_binding(runtime.workspace.root, runtime.dir, worker)
    if not runtime.worktree_factory:
        return
    if signoff and worker.parent_id is None:
        frontend_dispatched = any(w.parent_id == worker.id and w.template == "frontend_part"
                                  for w in runtime.workers.values())
        from .project_task_workflow import is_verification_only

        if is_verification_only(runtime.wf):
            from .heavy_browser_binding import has_browser_surface
            browser_required = has_browser_surface(runtime)
        else:
            browser_required = runtime.wf.entry == "frontend_part" or runtime.wf.entry == "root" and (
                frontend_dispatched or (runtime.dir / "browser-bindings").is_dir())
        if browser_required:
            from .frontend_candidate import require_verified_candidate
            require_verified_candidate(runtime, accept_handoffs=False)
    if worker.template=="candidate_review" and runtime.wf.entry=="root":
        from .heavy_browser_binding import candidate_binding
        pre=worker.dispatch_preflight or {}
        config=runtime.dir/"frontend-acceptance.json"
        candidate_binding(runtime.workspace.root,runtime.dir,
                          (worker.id,worker.delivery,pre.get("tool_directory") or pre.get("slice_checkout") or "."),
                          json.loads(config.read_text("utf8")) if config.is_file() else None)
    migrate_scope(runtime,worker)
    with runtime._lock:
        route_integration(runtime,worker)
    if worker.parent_id is None and (worker.dispatch_preflight or {}).get("integration_base"):
        tracked=query(runtime.workspace.root,"ls-files","-z").split("\0")
        boundary=[p for p in tracked if set(Path(p).parts).intersection({"preload","main","shared"})
                  and Path(p).suffix in (".ts",".js",".tsx",".mjs",".cjs")]
        with runtime._lock:
            scope=worker.check_scope
            files=list(dict.fromkeys([*scope["candidate_files"],*boundary]))
            if files!=scope["candidate_files"]:
                pre=worker.dispatch_preflight
                if scope_baseline(runtime.workspace.root,scope)!=pre["check_scope_baseline"]:
                    raise ValueError("整合检查基准已变化，不能扩展候选范围")
                save(runtime,worker,{**scope,"candidate_files":files},check_scope_cases(pre),"integration_inputs")


def migrate_scope(runtime,worker):
    scope=worker.check_scope
    pre=worker.dispatch_preflight or {}
    base=pre.get("layout_revision") or pre.get("slice_base") or pre.get("integration_base")
    if not scope or not base or pre.get("review_candidate"):
        return
    checkout=pre.get("slice_checkout",".")
    root=runtime.workspace.root
    tree=root/checkout
    if (tree/"pnpm-workspace.yaml").exists():
        return
    ancestor=query(tree,"merge-base","HEAD",query(root,"rev-parse","HEAD").strip()).strip()
    if ancestor==base:
        return
    if git_at(root,"merge-base","--is-ancestor",base,ancestor,timeout=30).returncode:
        return
    mapping=moved_paths(root,base,ancestor)
    if mapping is None and checkout == ".":
        return
    changed=remap_scope(scope,checkout,mapping) if mapping is not None else scope
    if changed==scope and scope_baseline(root,scope)==pre.get("check_scope_baseline"):
        return
    changed=with_check_helpers(root,changed)
    verified=[*(c["script"] for c in changed["checks"]),*changed.get("baseline_files",[])]
    own_template=(Path(__file__).parent/"check_assets/node_integration.py.in").read_text("utf8")
    own_hash=sha256(own_template.encode()).hexdigest()[:16]
    own=(Path(checkout)/".forchat-sandbox-tmp"/f"renderer-tests-{own_hash}.py").as_posix()
    baseline=scope_baseline(root,changed)
    if baseline is None:
        raise ValueError("当前检查或基准无法读取，不能签发新绑定")
    if own in verified:
        if (root/own).resolve()!=(root/own).absolute() or (root/own).read_text("utf8")!=own_template:
            raise ValueError("本地测试适配器已变更")
        verified=[p for p in verified if p!=own]
    external=[p for p in verified if not Path(p).is_relative_to(checkout)]
    from .check_evidence import file_fingerprints
    hashes=file_fingerprints(root,external)
    if hashes is None or any((pre.get("inputs",{}).get(p) or {}).get("sha256_at_dispatch")!=hashes[p] for p in external):
        raise ValueError("切片外的冻结参考发生变化或缺少派单哈希")
    relative=[Path(p).relative_to(checkout).as_posix() for p in verified if p not in external]
    verify_tracked_scope(tree, ancestor, relative)
    updates={"layout_revision":ancestor}
    if mapping is not None:
        def path(p):return (Path(checkout)/mapping(Path(p).relative_to(checkout).as_posix())).as_posix()
        if "outputs" in pre:
            updates["outputs"] = [path(p) for p in pre["outputs"]]
        if "output_baseline" in pre:
            updates["output_baseline"] = {path(p): h for p, h in pre["output_baseline"].items()}
    reason="layout_migration" if mapping is not None else "coordinator_check_update"
    with runtime._lock:
        if worker.check_scope is not scope:
            raise ValueError("验收范围已并发更新，请按最新范围重试")
        save(runtime,worker,changed,check_scope_cases(pre),reason,updates,expected_baseline=baseline)


def verify_tracked_scope(tree, approved, paths):
    if not paths:
        return
    tracked = set(query(tree, "ls-tree", "-r", "--name-only", "-z", approved, "--", *paths).split("\0"))
    if (not set(paths) <= tracked or any(not (tree / path).is_file() for path in paths)
            or git_at(tree, "diff", "--quiet", approved, "--", *paths, timeout=30).returncode):
        raise ValueError("当前检查或基准与统筹提交不同，不能签发新绑定")


def rebind_child_scope(runtime, worker, parent, approved):
    pre = worker.dispatch_preflight or {}
    checkout = pre.get("slice_checkout") or pre.get("tool_directory")
    scope = worker.check_scope
    if (runtime.wf.name != "heavy" or not runtime.workspace or not runtime.worktree_factory
            or worker.parent_id != parent.id or not checkout or not scope or not pre.get("check_scope_baseline")):
        raise ValueError("原实例缺少已登记的工作树或冻结检查")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", approved):
        raise ValueError("check_revision 须为完整 Git 提交")
    root = runtime.workspace.root
    tree = registered_slice(runtime.worktree_factory, root, checkout)
    parent_pre = parent.dispatch_preflight or {}
    parent_checkout = parent_pre.get("slice_checkout") or parent_pre.get("tool_directory")
    parent_tree = registered_slice(runtime.worktree_factory, root, parent_checkout) if parent_checkout else root
    for worktree in (parent_tree, tree):
        if git_at(worktree, "merge-base", "--is-ancestor", approved, "HEAD", timeout=30).returncode:
            raise ValueError("批准提交必须已进入直属父 Worker 和原负责人的工作树")

    cases = pre.get("acceptance_cases", [])
    owner = page_case_owner(cases)
    surface = Path(checkout) / "checks/frontend-acceptance.json"
    if any(Path(item["script"]).parent == surface.parent and Path(item["script"]).name == "verify_surface.py"
           and selects_page_owner(item.get("args", []), owner) for item in scope["checks"]):
        scope = {**scope, "baseline_files": list(dict.fromkeys([*scope.get("baseline_files", []), surface.as_posix()]))}
    scope = with_check_helpers(root, scope)
    inputs = [*(item["script"] for item in scope["checks"]), *scope.get("baseline_files", [])]
    updates = {"approved_check_commit": approved}
    if (dispatch := pre.get("browser_dispatch")) is not None:
        from .heavy_browser_binding import browser_check_revision

        if revision := browser_check_revision(tree, runtime.dir, dispatch, approved):
            manifest, updates["browser_dispatch"] = revision
            inputs = list(dict.fromkeys([*inputs, (Path(checkout) / manifest).as_posix()]))
    if any(not Path(path).is_relative_to(checkout) or (root / path).resolve() != root / path for path in inputs):
        raise ValueError("重绑只能批准原工作树内的检查文件")
    baseline = scope_baseline(root, scope)
    if not baseline:
        raise ValueError("当前检查或基准无法读取，不能签发新绑定")
    verify_tracked_scope(tree, approved, [Path(path).relative_to(checkout).as_posix() for path in inputs])
    save(runtime, worker, scope, cases, "parent_approved_check_revision",
         updates, expected_baseline=baseline)
