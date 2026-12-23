"""Translate the model's small set of actions to the template's exact grants."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from ..check_specs import DEFAULT_CHECK_TIMEOUT, relative_check_path
from ..command_result import normalize_run_command
from ..model_actions import (
    ACTIONS,
    HIDDEN,
    NAMES,
    VISUAL_MCP,
    action_call,
    action_spec,
    git_request,
    git_spec,
    model_text,
)
from ..primitives.report_read import normalize_wait_targets
from ..primitives.runtime_images import read_operation
from ..visual_mcp import analyze_image
from ..worker_browser import invoke_browser
from .candidate_verification import verification_leaf, verification_run
from .delivery.package_commands import package_invocation
from .dispatch_paths import checkpoint_path
from .dispatch_plan import uncovered_cases
from .requirement_recheck import rechecked_work
from .slice_merge import can_merge_slices
from .workflow_gates import can_dispatch_commit, deferred_acceptance, development_checks


def invoke_operation(execute, public, operation, raw, template):
    if public == "browser" and operation != "layout_diff":
        return invoke_browser(execute, raw, interactive="page_interact" in template.tools)
    if public == VISUAL_MCP:
        return analyze_image(operation, raw)
    return execute(raw)


def _children(runtime, worker):
    if not worker:
        return ()
    return tuple(w for w in list(getattr(runtime, "workers", {}).values()) if w.parent_id == worker.id)


def consider_delegation(runtime, worker, template):
    return bool(worker and not verification_leaf(worker) and development_checks(runtime.wf, template) and template.can_spawn
                and worker.depth < runtime.max_depth and not worker.written_paths and not worker.check_scope
                and worker.delivery == 1 and not _children(runtime, worker))


def _dispatch_spec(params, template, deferred):
    fields = params["properties"]
    if "children" not in fields:
        wait = fields.pop("wait")
        fields = {"children": {"type": "array", "items": params}, "wait": wait}
        params = {"type": "object", "required": ["children"], "properties": fields}
    fields["children"]["minItems"] = 1
    if deferred:
        fields.pop("manifest", None)
        params.pop("oneOf", None)
        params["required"] = ["children"]
        fields["children"]["description"] = (
            "按可独立交付的用户结果分组。可凭约定各自开发、自测的结果各填一项。"
            "共享同一实现的场景合在一起。不要把多个独立入口全部塞给首个实现者。")
        child_fields = fields["children"]["items"]["properties"]
        item = fields["children"]["items"]
        child_fields["recheck_of"] = {
            "type":"string", "minLength":1,
            "description":"仅复核本层已有提交的 FAIL 子项时填 wait 返回的负责人 ID，沿用原目标。"}
        item["required"] = [key for key in item["required"] if key != "acceptance_cases"]
        child_fields["task"]["description"] = "描述要交付的一项需求。新开发须同时填 acceptance_cases。"
        if template.required_review and "template" in child_fields:
            fields["children"]["description"] += (
                f" 正式独验需整合检查通过且无待交任务。单独派 template='{template.required_review}' 和 task，"
                "宿主继承验收目标。缺陷用 send 续派原负责人。")
        if "write_contract" in template.tools:
            fields["shared"] = {"type":"string", "description":"可选。只写本批共用的接口、样例和接线位置。"
                                 "与派工同时冻结，无需单独准备契约，同一段不必在子项中重复。"}
            if template.coordination_only and "acceptance_cases" in fields:
                mode = {"type":"string", "enum":["develop","verify"], "description":
                        "按本轮交付范围选。仅复验既有候选、无需改动产品时选 verify。需实现或修复时选 develop。"}
                fields["shared"]["description"] = (
                    "verify 写保留的版本和只读边界。develop 由你给共用接口、输入输出、错误语义、最小夹具和接线人。"
                    "宿主在开工前冻结并交给同批负责人。")
                params["properties"] = {"mode":mode, "shared": fields["shared"], **fields}
                params["required"] = []
                fields["children"]["description"] += (
                    " 首批需 mode 和 shared。开发时同批派出能独立开工的需求。verify 省略 children，"
                    "在顶层给出全部验收目标。后续开发按需追加 children，不重设 mode 和总目标。")
                fields["acceptance_cases"]["description"] = (
                    "verify 必填完整验收目标，需实拍的状态列 required_image。开发模式可省略，汇总各项。")
    if deferred and template and "board" in template.tools:
        from .board_specs import allow_pool
        allow_pool(params,template)
    if template and "wait_workers" not in template.tools:
        fields["wait"]["description"] = "默认等本批完成并返回结果。"
    return params


def tool_library(external):
    """The public catalogue, before selection by a specific role or phase."""
    from .runtime_specs import TOOL_SPECS
    operations = {**TOOL_SPECS, **{k:entry[0] for k,entry in external.items()}}
    return model_specs(list(operations.values()))


def model_specs(operations, template=None, *, deferred=False, dispatch=True, browser=True):
    tools = {}
    functions = {spec["function"]["name"]: spec["function"] for spec in operations}
    for spec in operations:
        fn = spec["function"]
        operation = fn["name"]
        if operation in HIDDEN or operation == "read_image":
            continue
        name = NAMES.get(operation, operation)
        if (name == "dispatch" and not dispatch) or (name == "browser" and not browser):
            continue
        if name in ACTIONS:
            if name not in tools:
                tools[name] = action_spec(name, functions)
            continue
        if operation == "git":
            if "bash" not in functions:
                tools["bash"] = git_spec()
            continue
        if operation == "update_worker_status":
            from .runtime_specs import TOOL_SPECS
            tools["rename"] = TOOL_SPECS["rename"]
            continue
        if name == "dispatch" and name in tools and operation == "spawn":
            continue
        if name != operation:
            spec = deepcopy(spec)
            fn = spec["function"]
            fn["name"] = name
            params = fn["parameters"]
            if name == "dispatch":
                fn["description"] = ("开发时用 shared 交接接口和最小样例，children 同批派出就绪需求，"
                                     "局部技术选型交给对应负责人。只读复验用 mode=verify，省略 children。"
                                     if template and template.coordination_only and deferred
                                     and "acceptance_cases" in params["properties"] else
                                     "一项或多项需求都用 children 数组。能独立交付的需求同批并行派出，自己负责接线与整体验收。"
                                     + fn["description"].partition("。")[2])
                fn["parameters"] = _dispatch_spec(params, template, deferred)
            if name == "send":
                if template and "workbench" not in template.can_spawn:
                    params["properties"].pop("command_plan", None)
                if deferred:
                    params["properties"].pop("write_paths", None)
                    if template.can_spawn:
                        params["properties"]["acceptance_cases"] = {
                            "type":"array", "items":{"type":"string","minLength":1}, "minItems":1, "uniqueItems":True,
                            "description":"续派有多个目标的已交付实现者时，指定本次要验证的目标原名。单目标自动沿用。FAIL 尚无逐项结果时，继续原范围可省略。独验不可缩减。"}
                    fn["description"] = ("向原负责人发差分和复验目标。多目标追加时填写 acceptance_cases，"
                                         "宿主按当前状态投递。仅需锁定某次交付时传 after_delivery，切勿猜轮次。"
                                         "给已结束同级的普通消息转交共同上级，不会自动续派。")
                    if template.implementation_worktree or template.coordination_only:
                        params["properties"]["progress_only"] = {
                            "type": "boolean", "description": "仅同步进展、环境信息或提醒时填 true。只发给正在执行的直属上级或子项，不唤醒已结束实例。"
                            "需要对方改动、复验或协调时省略。"}
            if name == "wait" and deferred:
                fn["description"] = "收取直属子项结果和验收回执。只合入已签收提交。收到中间提交时可继续派工。"
                fields = params["properties"]
                fields["timeout_seconds"]["description"] = (
                    "通常省略。默认等到子项结束、消息、中间提交或运行期限。仅有明确时限时指定秒数，超时不取消子项。")
                if can_dispatch_commit(template):
                    fields["until"] = {"type":"string","enum":["any","all","commit"],
                                       "description":"any 收到一项就继续。还有未派目标时也会因中间提交唤醒。"
                                                     "确需提交时用 commit，all 等指定项全部完成。"}
                if "merge" in fields:
                    fields["merge"]["description"] = "实现项默认合入。仅查看时传 false。"
                fields["include_receipts"]["description"] = "默认包含本轮验收回执。"
                fields["worker_ids"]["description"] = "省略时等直属子项，优先取回尚未合入的交付。可指定 worker_id 数组。"
        if deferred and template and template.coordination_only and name in ("write", "edit"):
            spec = deepcopy(spec)
            spec["function"]["description"] += (" 主控负责共享契约、纯类型、工程配置、架构和交付说明。"
                                                "产品逻辑与界面代码交给对应需求负责人。")
        if name in ("bash","wait") and "bash" in functions and "wait_workers" in functions:
            spec=deepcopy(spec)
            fields=spec["function"]["parameters"]["properties"]
            if name=="bash":
                fields["background"]={"type":"boolean","description":
                    "耗时命令可传 true，继承当前目录和环境，返回 job_id。默认随本地 Worker 和任务期限回收，显式超时优先。完成自动通知。常驻服务用 preview。"}
            else:
                fields["job_ids"]={"type":"array","items":{"type":"string"},"minItems":1,
                    "description":"等待自己通过 bash(background=true) 启动的后台任务。可用 until=any。历史任务只返回状态和退出码。"}
                fields["cancel"]={"type":"boolean","description":"仅停止 job_ids 所列任务并收取结果。"}
        tools[name] = spec
    if image_reader := functions.get("read_image"):
        spec = deepcopy(tools.get("read", {"type": "function", "function": image_reader}))
        fn = spec["function"]
        fn["name"] = "read"
        if "read" in tools:
            fn["description"] += " 图片传 path 读取整张图，固定参考图可加 reference:true。offset/limit/format 仅对文本生效。"
            fn["parameters"]["properties"]["reference"] = image_reader["parameters"]["properties"]["reference"]
        tools["read"] = spec
    return [_model_description(spec) for spec in tools.values()]


def _model_description(item):
    """Translate host-owned help only; keep field names and literal schema values intact."""
    if isinstance(item, list):
        return [_model_description(child) for child in item]
    if not isinstance(item, dict):
        return item
    return {k: model_text(v) if k == "description" and isinstance(v, str) else _model_description(v)
            for k, v in item.items()}


def wait_args(runtime, worker, template, args):
    if not deferred_acceptance(runtime.wf) or "job_ids" in args or "cancel" in args:
        return args
    args = dict(args)
    if args.get("wait") is True:
        del args["wait"]  # A flag copied from dispatch has no additional effect here.
    args.setdefault("include_receipts", True)
    children = _children(runtime, worker)
    if verification_run(worker) and template.coordination_only:
        args["merge"] = False
        if not args.get("worker_ids"):
            args["until"] = "all"
    if ("board" in template.tools and runtime._board.open_for(worker.id)
            and not args.get("worker_ids") and args.get("merge") is not False):
        args.setdefault("until","any")
    elif (can_dispatch_commit(template) and args.get("until", "any" if template.coordination_only else "all") == "any"
            and uncovered_cases(worker, children)):
        args["until"] = "commit"
    ids = args.get("worker_ids")
    if ids and isinstance(ids, list) and all(isinstance(w, str) for w in ids):
        targets = normalize_wait_targets(runtime.workers, ids, worker.id)
        children = [w for w in children if w.id in targets]
    elif "worker_ids" not in args and args.get("merge") is not False:
        # Read one consistent stream for this wait, including rotated segments.
        # A partial stays outstanding for sign-off, but is not a fresh wake-up
        # on every wait for a different sibling.
        collected, observed = set(), set()
        acknowledge = args.get("until") in ("any", "commit")
        for event in runtime.log.iter_events():
            if event.get("worker_id") != worker.id:
                continue
            kind = event.get("type")
            if kind == "slice_merged":
                collected.add((event["owner"], event.get("owner_delivery", 1)))
            elif kind == "slice_reconciled" and event.get("decision") == "integrated" and "owner_delivery" in event:
                collected.add((event["owner"], event["owner_delivery"]))
            elif acknowledge and kind == "worker_awakened" and event.get("delivery") == worker.delivery:
                observed.update(event.get("observed_incomplete", {}).items())
        covered = rechecked_work(runtime, worker)
        pending = [w for w in children if w.id not in covered and (
            w.id in runtime._followups or ((w.id, w.delivery) not in collected
            and not (w.status == "failed" and (w.id, w.delivery) in observed)))]
        if any(runtime.wf.workers[w.template].implementation_worktree for w in pending):
            # A previous review must not wake until=any during a repair or prevent
            # collection of the new implementation commits.
            pending = [w for w in pending if w.template != template.required_review
                       or w.status not in ("done", "failed") or w.id in runtime._followups]
        if pending and len(children) > len(pending):
            children = pending
            args["worker_ids"] = [w.id for w in children]
    if "merge" not in args and can_merge_slices(runtime, worker, template):
        if children and all(runtime.wf.workers[w.template].implementation_worktree for w in children):
            args["merge"] = True
    return args


def model_call(runtime, worker, template, name, args):
    if not isinstance(args, dict):
        return name, args
    if name == "run_checks" and template.implementation_worktree and isinstance(args.get("check_scope"), list):
        assigned = (worker.dispatch_preflight or {}).get("acceptance_cases", [])
        if not args.get("checks") or not assigned or args["check_scope"] != [c["name"] for c in assigned]:
            raise ValueError("check_scope 须是检查对象。子项沿用已派目标，直接提交 checks 和 candidate_files，不用重写目标。")
        args = {k:v for k,v in args.items() if k != "check_scope"}
    if name == "run_checks" and isinstance(args.get("check_scope"), dict):
        args = dict(args)
        scope = dict(args["check_scope"])
        frozen = getattr(worker, "check_scope", None)
        if (frozen and not scope and template.coordination_only
                and set(args) <= {"check_scope","timeout_seconds"}):
            timeout = frozen.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT)
            if args.get("timeout_seconds", timeout) != timeout:
                raise ValueError("本轮已冻结超时设置。请用 run_checks({}) 重跑原范围。")
            return name, {}
        for key in ("checks", "candidate_files", "baseline_files", "timeout_seconds"):
            if key in args:
                if key in scope and scope[key] != args[key]:
                    raise ValueError(f"check_scope 内外的 {key} 不一致，请只保留一份")
                scope[key] = args.pop(key)
        args["check_scope"] = scope
    if name == "edit" and "edit" in args:
        second = args["edit"]
        if (not isinstance(second, dict) or not args.get("path") or second.get("path") != args["path"]
                or "edits" in args):
            raise ValueError("一次 edit 只能改同一文件。多处替换请按顺序填写 edits 数组。")
        fields = {"old_string", "new_string", "replace_all"}
        first = {k:v for k,v in args.items() if k in fields}
        args = {k:v for k,v in args.items() if k not in fields and k != "edit"}
        args["edits"] = [first, {k:v for k,v in second.items() if k != "path"}]
    if name == "bash":
        if "workdir" in args:
            args = dict(args)
            directory = args.pop("workdir")
            if args.get("cwd", directory) != directory:
                raise ValueError("cwd 和 workdir 不一致，请只指定 cwd")
            args["cwd"] = directory
        if "command" in args:
            command, shell = normalize_run_command(args["command"], args.get("shell"))
            args = {**args, "command": command}
            if "shell" in args:
                args["shell"] = shell
            if template.implementation_worktree and package_invocation(command):
                args.setdefault("timeout_seconds", DEFAULT_CHECK_TIMEOUT)
    if name in ACTIONS:
        if name == "inspect" and "view" not in args and "inspect_worker" in template.tools:
            target = args.get("worker_id")
            target = runtime.workers.get(target) if isinstance(target, str) else None
            if target and not target.report:
                args = {**args, "view":"status"}
        operation, options = action_call(name, args, template.tools)
        if operation == "page_interact" and "name" in options:
            label = options.pop("name")
            png = isinstance(label, str) and label.lower().endswith(".png")
            if (not isinstance(label, str) or not label.strip() or label.startswith(".")
                    or any(c in label for c in "/\\:") or (Path(label).suffix and not png) or "@@" in label
                    or any(ord(c) < 32 for c in label)):
                raise ValueError("name 只填截图名称，指定文件请用 output")
            path = f".screenshots/{label}" if png else checkpoint_path(label, "final", [], "", None)
            options.setdefault("output", path)
        if name == "browser" and ("checkpoints" in options or deferred_acceptance(runtime.wf)):
            output = options.get("output")
            if relative_check_path(output) and Path(output).suffix.lower() == ".png":
                path = Path(output)
                if path.parent == Path(".") or path.parts[0] == getattr(worker, "id", None):
                    options["output"] = f".screenshots/{path.as_posix()}"
        return operation, options
    if name == "bash" and "git" in template.tools:
        scoped = template.command_scope or ()
        if "bash" in template.tools and any(args.get("command") == list(c.argv) for c in scoped):
            return name, args  # Named checks must still produce their normal command receipt.
        if ("bash" not in template.tools or scoped or template.command_after_dispatch
                or template.dispatch_acceptance == "commands") and (git := git_request(args)):
            return "git", git
    if name == "rename" and "rename" not in template.tools:
        if not template.explicit_tools or "update_worker_status" in template.tools:
            return "update_worker_status", args
    if name == "dispatch":
        args = dict(args)
        operation = "spawn_batch" if "spawn_batch" in template.tools else "spawn"
        if not ({"children", "manifest"} & args.keys()) and "task" in args:
            args = {"children": [{k:v for k,v in args.items() if k != "wait"}],
                    "wait": args.get("wait", "wait_workers" not in template.tools)}
        args.setdefault("wait", "wait_workers" not in template.tools)
        return operation, args
    if name == "wait":
        return "wait_workers", wait_args(runtime, worker, template, args)
    if name == "send":
        if "to" in args:
            args = dict(args)
            target = args.pop("to")
            if args.get("worker_id", target) != target:
                raise ValueError("to 和 worker_id 指向不同实例，请只指定 worker_id")
            args["worker_id"] = target
        return "send_worker", args
    if name in ("edit", "write") and name not in template.tools:
        return name + "_file", args
    if name == "read" and "read_image" in template.tools:
        if read_operation(template,args) == "read_image":
            return "read_image", {k:v for k,v in args.items() if k not in {"offset","limit","format"}}
        if args.get("reference") is False:
            return name, {k:v for k,v in args.items() if k != "reference"}
    return name, args
