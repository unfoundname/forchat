"""Bind a Heavy reviewer to a committed checkout and its acceptance manifest."""
import json
import re
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path

from .atomic_file import read_regular_file, write_atomic_text
from .frontend_candidate import (
    bound_receipt_identity,
    plan_fingerprint,
    project_path,
    read_saved_receipt,
    validate_plan,
    verified_receipt_screenshot,
    verifier_build,
)
from .heavy_check_scope import query
from .primitives.runtime_images import has_image, image_urls, vision_image_part
from .workflows.page_check_routing import page_case_owner

review_location = ContextVar("review_location",default=None)
review_page_scope = ContextVar("review_page_scope", default=None)
review_dispatch = ContextVar("review_dispatch", default=None)
_PLAN_FILES = ("forchat-input/frontend-acceptance.json", "checks/frontend-acceptance.json")
_COMMIT = re.compile(r"[a-f0-9]{40,64}\Z")
LEAN_VISUAL_WORKFLOW = "heavy-lean-verified"


def has_browser_surface(runtime):
    """Check for browser scope or a browser entry on the source candidate."""
    root, run = runtime.workspace.root, runtime.dir
    declared = (run / "frontend-acceptance.json", *(root / name for name in _PLAN_FILES))
    if any(path.exists() or path.is_symlink() for path in declared):
        return True
    if any((run / "browser-bindings").glob("*.json")):
        return True
    files = query(root, "ls-files", "-z").split("\0")
    return any(Path(name).suffix.lower() in {".html", ".tsx", ".jsx", ".vue", ".svelte"}
               for name in files)


def _plan_at(tree, ref, initial):
    if initial is not None:
        return initial, "运行冻结的 frontend-acceptance.json", None
    if not isinstance(ref, str) or not _COMMIT.fullmatch(ref):
        raise ValueError("本页派工未绑定含验收清单的起始提交")
    files = set(query(tree, "ls-tree", "-r", "--name-only", "-z", ref).split("\0"))
    for file in _PLAN_FILES:
        if file not in files:
            continue
        label = f"{file}（{ref[:12]}）"
        try:
            return json.loads(query(tree, "show", f"{ref}:{file}")), label, files
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label} 不是有效 JSON。第 {exc.lineno} 行第 {exc.colno} 列") from exc
    return None, f"提交 {ref[:12]} 的 checks/frontend-acceptance.json", files


def _frozen_plan(directory):
    if directory is not None and (config := directory / "frontend-acceptance.json").is_file():
        data = read_regular_file(config, 1024 * 1024)
        if data is None:
            raise ValueError("运行冻结的 frontend-acceptance.json 不可读")
        return json.loads(data)
    return None


def _scoped_plan(plan, label, owner):
    try:
        validate_plan(plan)
    except ValueError as exc:
        raise ValueError(f"{label} 无法执行。{exc}") from exc
    if owner is None:
        return plan
    cases = [case for case in plan["cases"] if case.get("owners") == [owner]]
    if not cases:
        raise ValueError(f"{label} 未声明 {owner} 的单页验收条目；为本页的用例填写 owners=[\"{owner}\"]，跨页条目由统筹执行")
    return {**plan, "cases": cases}


def _checkout(worker):
    pre = worker.dispatch_preflight or {}
    return pre.get("slice_checkout") or pre.get("tool_directory") or "."


def _browser_dispatch(authority, owner, plan):
    return {"authority": authority, "owner": owner, "case_ids": [case["id"] for case in plan["cases"]],
            "plan_sha256": plan_fingerprint(plan)}


def lean_visual_cases(plan):
    if plan is None:
        raise ValueError("Lean 整窗验收需要随运行冻结的 frontend-acceptance.json")
    validate_plan(plan)
    ids = plan.get("visual_cases")
    cases = {case["id"]: case for case in plan["cases"]}
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(case_id, str) or case_id not in cases for case_id in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("visual_cases 须指定互不重复的正式整窗截图用例编号")
    if not any(step["type"] in {"click", "press"} for case in cases.values() for step in case["steps"]):
        raise ValueError("整合浏览器用例须包含实际点击或键盘操作")
    return tuple(ids)


def prepare_lean_visual_dispatch(parent, template, root, reviewer, initial):
    if parent.parent_id is not None or template.name != reviewer:
        return {}
    if _checkout(parent) != ".":
        raise ValueError("Lean 整窗验收须使用当前整合工作树")
    commit = query(root, "rev-parse", "HEAD").strip()
    if not _COMMIT.fullmatch(commit):
        raise ValueError("无法锁定整窗验收的整合提交")
    if query(root, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=no"):
        raise ValueError("整窗验收须从已提交的干净整合候选取证")
    return {"browser_dispatch": {**_browser_dispatch(commit, None, initial), "candidate": commit}}


def _structural_review_checkout(checkout, head, base):
    """Attach optional Git provenance to a scoped review without a browser plan."""
    try:
        if query(checkout, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=no"):
            return {}
    except ValueError:
        return {}
    result = {"review_checkout_commit": head}
    if isinstance(base, str) and _COMMIT.fullmatch(base):
        try:
            changed = query(checkout, "diff", "--no-renames", "--name-only", "-z", base, head, "--")
        except ValueError:
            return result
        paths = changed.rstrip("\0").split("\0") if changed else []
        if len(paths) <= 32 and len(changed) <= 2400:
            result["review_checkout_changes"] = {"base": base, "paths": paths}
    return result


def prepare_browser_dispatch(parent, template, args, root, initial):
    """Freeze real browser ownership before a page worktree is allocated."""
    pre = parent.dispatch_preflight or {}
    review = template.name == "ui_acceptance"
    page_review = review and parent.template == "ui_page_lead"
    if template.name != "ui_page_lead" and not review:
        return {}
    inherited = pre.get("browser_dispatch") if page_review else None
    checkout = project_path(root, _checkout(parent))
    head = query(checkout, "rev-parse", "HEAD").strip()
    authority = inherited["authority"] if inherited else head
    plan, label, _ = _plan_at(checkout, authority, initial)
    if plan is None:
        if inherited:
            raise ValueError(f"{label} 不再可读，无法沿用原页面验收")
        if review:
            return _structural_review_checkout(checkout, head, pre.get("slice_base"))
        return {}  # Structural-only projects have no browser contract.
    cases = pre.get("acceptance_cases") if page_review else args.get("acceptance_cases")
    owner = page_case_owner(cases) if page_review or not review else None
    if (page_review or not review) and (not owner or not owner.startswith("owner:")):
        raise ValueError("单页派工须使用同一个 owner: 职责键；跨页范围交由前端统筹。")
    if not review and owner != args.get("dedupe_key"):
        raise ValueError(f"页面派工的 dedupe_key 必须与 owners 中的 {owner} 一致。")
    scoped = _scoped_plan(plan, label, owner)
    selected = [case["id"] for case in scoped["cases"]]
    if owner:
        foreign = {case["id"] for case in plan["cases"] if case["id"] not in selected}
        misplaced = foreign & {case.get("name") for case in cases if isinstance(case.get("name"), str)}
        if misplaced:
            raise ValueError(f"{owner} 的派工引用了其他职责或整合浏览器用例：{'、'.join(sorted(misplaced))}。")
    _check_dispatch(scoped, owner, inherited)
    dispatch = _browser_dispatch(authority, owner, scoped)
    if review:
        dispatch["candidate"] = head
    return {"browser_dispatch": dispatch}


def browser_check_revision(tree, directory, prior, approved):
    """Rebind a repository-owned browser plan after the caller verifies both committed checkouts."""
    initial = _frozen_plan(directory)
    owner = prior["owner"]
    old_plan, label, _ = _plan_at(tree, prior["authority"], initial)
    previous = _scoped_plan(old_plan, label, owner)
    _check_dispatch(previous, owner, prior)
    if initial is not None:
        return None
    if query(tree, "merge-base", prior["authority"], approved).strip() != prior["authority"]:
        raise ValueError("浏览器清单的批准提交须承接原派发基准")
    new_plan, label, files = _plan_at(tree, approved, None)
    updated = _scoped_plan(new_plan, label, owner)
    by_id = {case["id"]: case for case in updated["cases"]}
    for case in previous["cases"]:
        revised = by_id.get(case["id"])
        if revised is None or revised.get("owners") != case.get("owners"):
            raise ValueError(f"新版浏览器清单不得删减原用例或改变原职责：{case['id']}")
    filename = next(file for file in _PLAN_FILES if file in files)
    return filename, _browser_dispatch(approved, owner, updated)


def attach_reviewer(runtime):
    lean_visual = runtime.wf.name == LEAN_VISUAL_WORKFLOW
    if runtime.wf.name != "heavy" and not lean_visual:
        return runtime
    initial = _frozen_plan(getattr(runtime, "dir", None))
    if lean_visual:
        visual_cases = lean_visual_cases(initial)
        entry = runtime.wf.workers[runtime.wf.entry]
        reviewer = runtime.wf.workers.get(entry.required_review)
        if (not reviewer or "verify_frontend_candidate" not in reviewer.tools
                or "verify_frontend_candidate" not in runtime.external):
            raise ValueError("Lean 整窗验收须授权直属独验使用 verify_frontend_candidate")
        note = ("整窗签收先执行 verify_frontend_candidate({})，再用返回的回执与 screenshot_case "
                "打开这些实际截图：" + "、".join(visual_cases) + "。读取图片后才报告各状态的整窗判断。")
        runtime.wf = replace(runtime.wf, workers={**runtime.wf.workers,
                             reviewer.name: replace(reviewer, role=f"{reviewer.role}\n\n{note}")})
        runtime.prepare_browser_dispatch = lambda parent, template, args, project: prepare_lean_visual_dispatch(
            parent, template, project, reviewer.name, initial)
        runtime.browser_signoff = lambda worker: require_browser_signoff(
            runtime, worker, reviewer_template=reviewer.name, visual_cases=visual_cases)
    elif initial is not None:
        runtime._frozen_page_owners = frozenset(
            owner for case in initial["cases"] if (owner := page_case_owner([case])))
    if not lean_visual:
        if getattr(runtime, "worktree_factory", None) and "verify_frontend_candidate" in runtime.external:
            runtime.prepare_browser_dispatch = lambda parent, template, args, project: prepare_browser_dispatch(
                parent, template, args, project, initial)
        runtime.browser_signoff = lambda worker: require_browser_signoff(runtime, worker)
    previous = runtime.worker_context
    @contextmanager
    def context(wid):
        worker = runtime.workers[wid]
        pre = worker.dispatch_preflight or {}
        checkout = pre.get("tool_directory") or pre.get("slice_checkout") or "."
        source = pre.get("browser_binding_source") if worker.delivery == 1 else None
        token = review_location.set((wid, worker.delivery, checkout, source) if source else (wid, worker.delivery, checkout))
        dispatch_token = review_dispatch.set(pre.get("browser_dispatch"))
        page_scope = None
        parent_dispatch = pre.get("review_parent", {})
        page_review = worker.template == "ui_acceptance" and parent_dispatch.get("template") == "ui_page_lead"
        if worker.template == "ui_page_lead" or page_review:
            owner = page_case_owner(pre.get("acceptance_cases"))
            base = parent_dispatch.get("slice_base") if page_review else pre.get("slice_base")
            page_scope = (owner, pre.get("layout_revision") or base, page_review)
        page_token = review_page_scope.set(page_scope)
        try:
            with previous(wid) if previous else nullcontext():
                yield
        finally:
            review_page_scope.reset(page_token)
            review_dispatch.reset(dispatch_token)
            review_location.reset(token)
    runtime.worker_context = context
    return runtime


def _unchanged_binding(root, folder, checkout, source):
    saved = json.loads(project_path(folder, source).read_text("utf8"))
    tree = project_path(root, checkout)
    if saved["checkout"] != checkout or query(tree, "rev-parse", "HEAD").strip() != saved["commit"]:
        raise ValueError("原独验的浏览器候选提交已变化，请提交新候选后重新验收。")
    return saved


def reviewer_replacement_binding(root, run_dir, worker):
    folder = run_dir / "browser-bindings"
    source = f"{worker.id}-{worker.delivery}.json"
    if not project_path(folder, source).is_file():
        return {}
    pre = worker.dispatch_preflight or {}
    checkout = pre.get("tool_directory") or pre.get("slice_checkout") or "."
    _unchanged_binding(root, folder, checkout, source)
    return {"browser_binding_source": source}


def _check_dispatch(plan, owner, dispatch):
    if dispatch and (dispatch["owner"] != owner or dispatch["plan_sha256"] != plan_fingerprint(plan)
                     or dispatch["case_ids"] != [case["id"] for case in plan["cases"]]):
        raise ValueError("浏览器清单与宿主派工中的职责或断言不同。请沿用派工清单。")


def candidate_binding(root, run_dir, location, initial_plan=None, *, page_scope=None, dispatch=None,
                      read_only=False, transient=False):
    wid,delivery,checkout,*replaced = location
    folder = run_dir/"browser-bindings"
    persist = not (read_only or transient)
    if persist:
        folder.mkdir(exist_ok=True)
    tree = project_path(root,checkout)
    if tree!=root and query(tree,"rev-parse","--path-format=absolute","--git-common-dir").strip().replace("\\","/").lower()!=query(root,"rev-parse","--path-format=absolute","--git-common-dir").strip().replace("\\","/").lower():
        raise ValueError("候选工作树不属于本轮仓库")
    commit = None
    owner = None
    if page_scope is not None:
        owner, base, *mode = page_scope
        pinned_review = bool(mode and mode[0])
        if not isinstance(owner, str) or not owner.startswith("owner:"):
            raise ValueError("本页派工缺少唯一、可核对的 owner: 职责键")
        if not pinned_review:
            # An author can verify each new commit, while an independent reviewer
            # keeps the same artifact revision throughout one delivery.
            commit = query(tree, "rev-parse", "HEAD").strip()
            if not re.fullmatch(r"[a-f0-9]{40,64}", commit):
                raise ValueError("无法锁定本页的候选提交")
    suffix = f"-{commit}" if owner and commit else ""
    path = project_path(folder,f"{wid}-{delivery}{suffix}.json")
    if replaced:
        saved = _unchanged_binding(root, folder, checkout, replaced[0])
        if saved.get("page_owner") != owner:
            raise ValueError("原独验的浏览器覆盖范围已变化。")
        _check_dispatch(saved["plan"], owner, dispatch)
        if persist and not path.is_file():
            write_atomic_text(path, json.dumps(saved, ensure_ascii=False))
        return tree, saved
    if path.is_file():
        saved = json.loads(path.read_text("utf8"))
        if saved["checkout"] != checkout or saved.get("page_owner") != owner:
            raise ValueError("本轮独验的工作树已改变")
        _check_dispatch(saved["plan"], owner, dispatch)
        if dispatch and not read_only and (owner is None or pinned_review):
            if query(tree, "rev-parse", "HEAD").strip() != saved["commit"]:
                raise ValueError("本轮浏览器候选提交已变化，请先续派再验收。")
        return tree,saved
    # A page reviewer can inspect an existing receipt for the exact dispatched
    # checkout and frozen scope. A read never persists its independent binding.
    if read_only and not owner and dispatch is None:
        raise ValueError("当前候选还没有本实例的浏览器验收绑定，请先执行冻结验收或指定已有的 receipt")
    commit = commit or query(tree,"rev-parse","HEAD").strip()
    if (owner or dispatch is not None) and not _COMMIT.fullmatch(commit):
        raise ValueError("无法锁定本页的候选提交")
    if dispatch and delivery == 1 and dispatch.get("candidate") not in (None, commit):
        raise ValueError("本轮浏览器候选在派发后已经改变，请确认新候选后续派。")
    authority = dispatch["authority"] if dispatch else base if owner else commit
    plan, plan_source, files = _plan_at(tree, authority, initial_plan)
    coverage = "page_scope" if owner else "declared_suite"
    if plan is None:
        if owner:
            raise ValueError(f"本页缺少冻结验收清单，无法核对 {owner} 的浏览器覆盖")
        configs=sorted(f for f in files if Path(f).name in {"vite.web.config.ts","electron.vite.config.ts","vite.config.ts"})
        if len(configs)!=1:
            raise ValueError("须由统筹提交 checks/frontend-acceptance.json 指定唯一前端入口")
        config=configs[0]
        package=Path(config).parent
        ts=(package/"tsconfig.web.json").as_posix()
        if ts not in files:
            ts=(package/"tsconfig.json").as_posix()
        plan={"configs":[ts],"vite_config":config,"package_dir":package.as_posix(),
              "cases":[{"id":"rendered-entry","expected":"浏览器渲染应用正文且无启动异常",
                        "query":"mock=1","ready":"body > :not(script):not(style) > *",
                        "steps":[{"type":"evaluate","label":"可见内容","js":"() => !!document.body.innerText.trim() && !document.querySelector('#boot-error[data-active=\"1\"]')","assert":True}],
                        "check_page_errors":True}]}
        coverage="entry_smoke"
        plan_source="宿主入口冒烟检查"
    plan = _scoped_plan(plan, plan_source, owner)
    _check_dispatch(plan, owner, dispatch)
    data={"checkout":checkout,"commit":commit,"coverage":coverage,"plan":plan}
    if owner:
        data["page_owner"] = owner
    if persist:
        write_atomic_text(path,json.dumps(data,ensure_ascii=False))
    return tree,data


def require_browser_signoff(runtime, worker, *, reviewer_template="ui_acceptance", visual_cases=()):
    if worker.template != reviewer_template:
        return
    dispatch = (getattr(worker, "dispatch_preflight", None) or {}).get("browser_dispatch")
    if not dispatch:
        if visual_cases:
            raise ValueError("无本轮冻结的整窗验收派单")
        return
    directory, root = runtime.dir, runtime.workspace.root
    initial = _frozen_plan(directory)
    owner = dispatch["owner"]
    location = (worker.id, worker.delivery, _checkout(worker))
    _, binding = candidate_binding(root, directory, location, initial,
                                   page_scope=(owner, dispatch["authority"], True) if owner else None,
                                   dispatch=dispatch, read_only=True)
    tree = project_path(root, binding["checkout"])
    if (query(tree, "rev-parse", "HEAD").strip() != binding["commit"]
            or plan_fingerprint(binding["plan"]) != dispatch["plan_sha256"]):
        raise ValueError("本轮浏览器回执对应的候选或检查清单已变化，请续派独验后再签收。")
    identity = bound_receipt_identity(binding, verifier_build())
    results = [event for event in runtime.log.iter_events("tools")
               if event["type"] == "tool_result" and event.get("worker_id") == worker.id
               and event.get("delivery") == worker.delivery and event.get("tool") == "verify_frontend_candidate"]
    missing_images = None
    for event in reversed(results):
        try:
            result = json.loads(event["result"])
            if result.get("passed") is not True:
                continue
            receipt = read_saved_receipt(directory, result["file"])
            if receipt.get("passed") is not True or any(receipt.get(key) != val for key, val in identity.items()):
                continue
            rows = {row["id"]: row for row in receipt["checks"]}
            expected_images = {}
            for case_id in dispatch["case_ids"]:
                row = rows[case_id]
                if row.get("passed") is not True:
                    break
                data, _ = verified_receipt_screenshot(directory, receipt, case_id)
                if case_id in visual_cases:
                    expected_images[case_id] = vision_image_part("image/png", data, preview_edge=1280)["image_url"]["url"]
            else:
                if expected_images:
                    messages = runtime._live_messages.get(worker.id, [])
                    delivered = {url for message in messages if has_image(message) for url in image_urls(message)}
                    missing_images = [case_id for case_id, url in expected_images.items() if url not in delivered]
                    if missing_images:
                        continue
                return receipt["file"]
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    if missing_images:
        raise ValueError("当前模型上下文缺少已验整窗截图：" + "、".join(missing_images)
                         + "。请用 verify_frontend_candidate 的 screenshot_case 补读并确认模型支持视觉。")
    raise ValueError("缺少本实例本轮通过的正式浏览器断言或截图。请运行 verify_frontend_candidate({}) 后再签收。")
