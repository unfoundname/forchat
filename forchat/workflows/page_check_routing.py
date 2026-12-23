"""Place a whole-surface gate on the coordinator, preserving its existing frozen checks."""
import copy
from pathlib import Path

from ..check_specs import check_key
from ..primitives.check_receipt import scope_baseline
from .check_binding import bind_updated_scope


def page_case_owner(cases):
    if not isinstance(cases, list) or not cases or any(not isinstance(case, dict) for case in cases):
        return None
    declared = cases[0].get("owners")
    if (isinstance(declared, list) and len(declared) == 1 and isinstance(declared[0], str)
            and all(case.get("owners") == declared for case in cases)):
        return declared[0]
    return None


def browser_owner_problem(runtime, template, cases):
    owners = getattr(runtime, "_frozen_page_owners", None)
    if owners and template.name == "ui_page_lead" and page_case_owner(cases) not in owners:
        return ("ui_page_lead 须对应冻结浏览器清单中的一个单页职责。"
                "跨页和整合门禁由统筹在整合提交运行 run_checks，交 ui_acceptance 独立验收。"
                f"已绑定的页面职责：{'、'.join(sorted(owners))}。")
    return None


def selects_page_owner(args, owner):
    if not owner:
        return False
    markers = [i for i, arg in enumerate(args) if arg == "--owner" or arg.startswith("--owner=")]
    return len(markers) == 1 and args[markers[0]:markers[0] + 2] == ["--owner", owner]


def route_page_checks(runtime, parent, project, parent_tree, template, args):
    if not template.implementation_worktree or not template.shared_check_script:
        return args
    parent_tree = parent_tree or "."
    paths = args.get("paths", [])
    if len(paths) != 1:
        return args
    tree = Path(paths[0])
    owner = args.get("dedupe_key")
    scope = args.get("check_scope") or {}
    cases = {c.get("name"): c for c in args.get("acceptance_cases") or [] if isinstance(c,dict) and isinstance(c.get("name"),str)}
    shared = tree / template.shared_check_script
    def parent_path(path):
        return (Path(parent_tree) / Path(path).relative_to(tree)).as_posix()
    routed = []
    local = []
    for item in scope.get("checks", []):
        case = cases.get(item.get("name") or item["script"], {})
        argv = item.get("args") or []
        broad = len(set(case.get("owners") or [])) > 1 if isinstance(case.get("owners"),list) and all(isinstance(v,str) for v in case["owners"]) else False
        if Path(item["script"]) != shared:
            if broad:
                raise ValueError("跨页检查须通过统筹的共享验收入口登记")
            local.append(item)
            continue
        if not broad and selects_page_owner(argv, owner):
            local.append(item)
            continue
        if case.get("owners") is not None and not broad:
            raise ValueError(f"单页签收须用支持 --owner 的脚本，参数传 --owner {owner}，"
                             f"用例 owners=[{owner}]。--page 不能代替 owner。")
        if not argv or any(v == "--owner" for v in argv):
            raise ValueError("共享入口需要明确的本页 owner 或整合场景参数")
        check = {**item, "cwd":parent_path(item.get("cwd",".")), "script":parent_path(item["script"])}
        routed.append((check,case))
    if not routed:
        return args
    if "required_checks" in args and (not isinstance(args["required_checks"],list) or
            list(map(check_key,args["required_checks"])) != list(map(check_key,scope["checks"]))):
        raise ValueError("required_checks 与原始 check_scope.checks 不一致")
    with runtime._lock:
        current = parent.check_scope
        if not current:
            raise ValueError("跨页验收缺少统筹的整合候选，请先绑定统筹范围")
        pre = parent.dispatch_preflight or {}
        old = pre.get("check_scope_baseline")
        if old and scope_baseline(project,current) != old:
            raise ValueError("统筹的原冻结基准已变化，不能用跨页派单覆盖")
        merged = copy.deepcopy(current)
        states = copy.deepcopy(pre.get("acceptance_cases", []))
        for check,case in routed:
            names = {c.get("name") or c["script"]:check_key(c) for c in merged["checks"]}
            key = check_key(check)
            name = check.get("name") or check["script"]
            if name in names and names[name] != key:
                raise ValueError(f"统筹已有不同的同名检查：{name}")
            if key not in names.values():
                merged["checks"].append(check)
                states.append({"name":name,"setup":case.get("setup") or "在合并后的候选执行",
                               "expected":case.get("expected") or "整合断言全部通过"})
        for field in ("candidate_files","baseline_files"):
            values = [parent_path(p) for p in scope.get(field, [])]
            if values:
                merged[field] = list(dict.fromkeys([*merged.get(field,[]), *values]))
        if merged != current:
            bind_updated_scope(runtime,parent,project,merged,states,owner=owner)
    labels = "、".join(c.get("name") or c["script"] for c, _ in routed)
    if local:
        routed_names = {c.get("name") or c["script"] for c,_ in routed}
        remaining = [case for case in args.get("acceptance_cases",[]) if not isinstance(case,dict) or case.get("name") not in routed_names]
        result = {**args, "check_scope": {**scope, "checks":local}, "acceptance_cases":remaining}
        if "required_checks" in args:
            result["required_checks"] = local
        return result
    raise ValueError(f"整页检查已绑定到统筹的合并候选：{labels}。统筹 run_checks({{}}) 会执行它。"
                     f"请仅以 --owner {owner} 和本地断言重新派发；不得删除统筹的整合检查。")
