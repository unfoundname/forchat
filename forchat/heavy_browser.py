"""Verify candidate reachability from the browser before collecting Heavy evidence."""
import json
from urllib.parse import urlsplit

from .tools._candidate_browser import FROZEN_CANDIDATE_HOST, candidate_evidence


def bind_candidate_browser(tools, root=None, run_dir=None, *, receipt_only=None, frozen_cache=None):
    def wrap(invoke):
        def guarded(raw):
            try:
                args = json.loads(raw)
                if isinstance(args, dict) and any(
                    urlsplit(args[key]).hostname == FROZEN_CANDIDATE_HOST
                    for key in ("url", "reference", "candidate") if isinstance(args.get(key), str)
                ):
                    return "错误：这是冻结候选回执内的归档地址。使用 verify_frontend_candidate 的 case_id 或 probe 查看。"
            except (TypeError, ValueError):
                pass
            with candidate_evidence():
                return invoke(raw)
        return guarded

    result = {name: (spec, wrap(invoke)) if name in {
        "page_layout", "page_interact", "page_screenshot", "page_element_screenshot", "page_text",
        "page_outline", "page_components", "layout_diff"
    } else (spec, invoke) for name, (spec, invoke) in tools.items()}
    if root and run_dir and "verify_frontend_candidate" in result:
        from .atomic_file import write_atomic_text
        from .frontend_candidate import (
            RECEIPT_PATH,
            CandidateHostError,
            bound_receipt_identity,
            open_receipt_screenshot,
            read_bound_receipt,
            read_saved_receipt,
            supplemental_plan,
            verifier_build,
            verify,
        )
        from .isolation import workspace
        from .tool_bridge import bind_tool_context
        from .tools.verify_frontend_candidate import candidate_runner
        config = run_dir / "frontend-acceptance.json"
        prepared_dependencies = {"frozen_cache": frozen_cache} if frozen_cache is not None else {}
        if root.is_dir():
            initial_plan = json.loads(config.read_text("utf-8")) if config.is_file() else None
            build = verifier_build()
            fault = run_dir / "frontend-host-failure.json"
            def run_candidate(saved="", *, rerun_reason="", native_ipc=False, screenshot_case="", readback=False,
                              probe=None):
                from .heavy_browser_binding import (
                    candidate_binding,
                    review_dispatch,
                    review_location,
                    review_page_scope,
                )
                page_scope = review_page_scope.get()
                if receipt_only is not None and (
                        saved != receipt_only or native_ipc or rerun_reason or screenshot_case or readback
                        or probe is not None):
                    raise ValueError("本次只读复核仅允许补读指定回执")
                if saved and screenshot_case:
                    return open_receipt_screenshot(run_dir, run_candidate(saved), screenshot_case, workspace())
                if saved and probe is None:
                    if page_scope is not None:
                        evidence = read_saved_receipt(run_dir, saved)
                        if (evidence.get("coverage") not in {"page_scope", "supplemental"}
                                or evidence.get("page_owner") != page_scope[0]):
                            raise ValueError("页面负责人只能补读本职责的页面回执")
                        return evidence
                    if initial_plan is not None or receipt_only is not None:
                        return read_saved_receipt(run_dir, saved, frozen_plan=initial_plan)
                if page_scope is not None and native_ipc:
                    raise ValueError("原生 IPC 由整合独验执行")
                location=review_location.get()
                implicit_read = not saved and bool(readback or screenshot_case)
                if location:
                    tree,binding=candidate_binding(root,run_dir,location,initial_plan,page_scope=page_scope,
                                                   dispatch=review_dispatch.get(), read_only=implicit_read, transient=probe is not None)
                elif initial_plan and not implicit_read and probe is None:
                    tree,binding=root,{"plan":initial_plan,"commit":None,"coverage":"declared_suite"}
                else:
                    raise ValueError("缺少宿主派发的独验实例")
                if implicit_read:
                    evidence = read_bound_receipt(run_dir, binding, build)
                    if screenshot_case:
                        return open_receipt_screenshot(run_dir, evidence, screenshot_case, workspace())
                    return evidence
                if probe is not None:
                    if saved:
                        original = read_saved_receipt(run_dir, saved)
                        if any(original.get(key) != value for key, value in bound_receipt_identity(binding, build).items()):
                            raise ValueError("补充取证引用的回执与本实例当前候选、职责或冻结范围不一致。")
                    plan = supplemental_plan(binding, probe)
                    receipt = verify(tree, run_dir, plan, build, ref=binding["commit"], coverage="supplemental",
                                     repository_root=root, page_owner=binding.get("page_owner"), probe_only=True,
                                     **prepared_dependencies,
                                     **({"rerun_reason": rerun_reason} if rerun_reason else {}))
                    case_id = plan["cases"][0]["id"]
                    if any(row["id"] == case_id and row.get("screenshot") for row in receipt["checks"]):
                        receipt = {**receipt, "probe_image": open_receipt_screenshot(run_dir, receipt, case_id, workspace())}
                    return receipt
                plan=binding["plan"]
                native=None
                if native_ipc:
                    profile=run_dir/"native-ipc.json"
                    native=json.loads(profile.read_text("utf8")) if profile.is_file() else plan.get("native_ipc")
                    if not isinstance(native,dict):
                        raise ValueError("本轮没有冻结的原生 IPC 契约")
                if saved:
                    return read_saved_receipt(run_dir, saved, frozen_plan=plan)
                try:
                    receipt = verify(tree, run_dir, plan, build, rerun_reason=rerun_reason,
                                     ref=binding["commit"] or "HEAD",coverage=binding["coverage"],repository_root=root,
                                     native_profile=native,page_owner=binding.get("page_owner"),**prepared_dependencies)
                except CandidateHostError as exc:
                    if page_scope is None:
                        write_atomic_text(fault,json.dumps({"build":build,"error":str(exc)}, ensure_ascii=False))
                    raise
                if page_scope is None:
                    fault.unlink(missing_ok=True)
                return receipt
            bound = bind_tool_context("verify_frontend_candidate", candidate_runner, run_candidate)
            bound["verify_frontend_candidate"][1].repeatable_after_interruption = True
            result.update(bound)
            if "read" in result:
                spec, read_file = result["read"]

                def read_with_receipt_hint(raw):
                    response = read_file(raw)
                    if not isinstance(response, str) or not response.startswith("错误：文件不存在"):
                        return response
                    path = json.loads(raw or "{}").get("path")
                    if not isinstance(path, str):
                        return response
                    receipt = "/".join(path.replace("\\", "/").split("/")[-3:])
                    if not RECEIPT_PATH.fullmatch(receipt):
                        return response
                    args = json.dumps({"receipt": receipt}, ensure_ascii=False)
                    return f"错误：这是运行回执引用。请调用 verify_frontend_candidate({args}) 补读。"

                result["read"] = spec, read_with_receipt_hint
    return result
