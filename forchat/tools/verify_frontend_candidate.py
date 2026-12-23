"""Host-bound verification of a committed frontend candidate."""
import json
from contextvars import ContextVar
from copy import deepcopy

from ..frontend_probe import PROBE_SCHEMA, RECEIPT_PATH
from ..registry import REGISTRY, tool

candidate_runner = ContextVar("frontend_candidate_runner", default=None)

def _native_summary(evidence):
    summary = {key:evidence.get(key) for key in (
        "commit","file","passed","coverage","phases","error","broker_exit","transport","backend_transport")}
    checks = evidence.get("checks", [])
    summary["routes_passed"] = sum(c.get("passed") is True and c.get("ipc_case","").startswith("route ") for c in checks)
    summary["business_calls"] = [c for c in checks if c.get("ipc_case","").startswith("invoke ")]
    summary["events_passed"] = [c["ipc_case"] for c in checks if c.get("passed") and c.get("ipc_case","").startswith("event ")]
    summary["unsubscribe_observations"] = {c["ipc_case"]: c.get("actual") for c in checks
                                           if c.get("ipc_case","").startswith("event ")}
    summary["event_sequence"] = "发送其他主题 0、本主题 1，取消 first 后发送 2，取消 second 后发送 3；观察各监听器实际收到的编号。"
    summary["assertions"] = len(checks)
    return json.dumps(summary,ensure_ascii=False)


@tool(description="验证当前候选。case_id 补读断言步骤，screenshot_case 补读原图；两个编号相同时一次返回步骤和原图。默认使用当前绑定的回执，也可传 receipt。新提交自动实跑，重复测量填写 rerun_reason。原生 IPC 复验传 native_ipc=true。",
      params={"receipt": "本工具返回的 file 字段，例如 artifacts/candidate-0123456789ab-01234567/receipt.json。"
                         "commit、归档指纹和 run_checks 基准哈希用于核对。留空可按当前绑定补读。"
                         "与 probe 同时使用时，回执须匹配本实例的当前候选与范围。",
              "rerun_reason": "重复测量原因，和 probe 同在顶层，最多 500 字。",
              "probe": "在同一冻结路由补充取证，不属于正式签收。base_case_id 选已有用例；"
                       "viewport 为 [宽,高]；steps 最多十二步，例如 {type:click,selector:'button[name=x]'}，"
                       "等待用 {type:wait,ms:300}。支持 hover、fill、type、press、scroll；"
                       "selectors 使用 Playwright 选择器，可另填 bounds、computed_styles。"
                       "reduced_motion 可选 reduce 或 no-preference。pointer_down 默认只按住。"
                       "另传 pointer_release=true 会在原处松开，记录两个状态，可能触发 click。"})
def verify_frontend_candidate(receipt: str = "", rerun_reason: str = "", native_ipc: bool = False,
                              screenshot_case: str = "", case_id: str = "", probe: dict | None = None) -> str:
    runner = candidate_runner.get()
    if runner is None:
        return "错误：本轮未绑定候选验收配置"
    if probe is not None:
        conflicts = [key for key, value in (("native_ipc", native_ipc), ("screenshot_case", screenshot_case),
                                             ("case_id", case_id)) if value]
        if conflicts:
            return "错误：probe 不能与 " + "、".join(conflicts) + " 同时传入。"
        if isinstance(probe, dict) and "rerun_reason" in probe:
            misplaced_reason = probe["rerun_reason"]
            if rerun_reason and rerun_reason != misplaced_reason:
                return "错误：顶层 rerun_reason 与 probe.rerun_reason 不一致，请只传一个顶层 rerun_reason。"
            rerun_reason = misplaced_reason
            probe = {field: value for field, value in probe.items() if field != "rerun_reason"}
        if not isinstance(rerun_reason, str) or len(rerun_reason) > 500:
            return "错误：rerun_reason 须为不超过 500 字的原因"
        if isinstance(probe, dict) and "receipt" in probe:
            misplaced = probe["receipt"]
            if not isinstance(misplaced, str) or not RECEIPT_PATH.fullmatch(misplaced):
                return "错误：probe.receipt 须为本工具返回的 file，请传到顶层 receipt。"
            if receipt and receipt != misplaced:
                return "错误：顶层 receipt 与 probe.receipt 不一致，请只传一个顶层 receipt。"
            receipt = misplaced
            probe = {field: value for field, value in probe.items() if field != "receipt"}
        provenance = {"saved": receipt} if receipt else {}
        if reason := rerun_reason.strip():
            provenance["rerun_reason"] = reason
        evidence = runner(probe=probe, **provenance)
        summary = {key: evidence[key] for key in ("commit", "file", "coverage", "passed", "checks")}
        image = evidence.get("probe_image")
        if image:
            summary["image_path"] = image.removeprefix("@@IMAGE:").removesuffix("@@")
        return json.dumps(summary, ensure_ascii=False) + ("\n" + image if image else "")
    if case_id:
        if native_ipc or rerun_reason or (screenshot_case and screenshot_case != case_id):
            return "错误：补读步骤和原图须使用同一断言编号，或分开读取。"
        saved = runner(receipt) if receipt else runner(readback=True)
        case = next((row for row in saved["checks"] if (row.get("id") or row.get("ipc_case")) == case_id), None)
        if case is None:
            return "错误：该回执没有这个断言，请使用回执中的 id。"
        summary = json.dumps({"commit": saved["commit"], "file": saved["file"], "case": case}, ensure_ascii=False)
        if screenshot_case and case.get("screenshot"):
            return summary + "\n" + runner(saved["file"], screenshot_case=screenshot_case)
        return summary
    if screenshot_case:
        if native_ipc or rerun_reason:
            return "错误：查看截图只需传 screenshot_case，亦可指定已有的 receipt。"
        return runner(receipt, screenshot_case=screenshot_case)
    if native_ipc:
        if receipt or rerun_reason:
            return "错误：原生 IPC 实测不要同时传补读路径或重复测量原因"
        evidence=runner(native_ipc=True)
        return _native_summary(evidence)
    if not isinstance(rerun_reason, str) or len(rerun_reason) > 500:
        return "错误：rerun_reason 须为不超过 500 字的原因"
    rerun_reason = rerun_reason.strip()
    reread = bool(receipt)
    if reread and rerun_reason:
        return "错误：请在补读回执和强制复测中选择一项"
    if rerun_reason:
        receipt = runner(rerun_reason=rerun_reason)
    else:
        receipt = runner(receipt) if reread else runner()
    if receipt.get("coverage")=="native_ipc":
        return _native_summary(receipt)
    summary = {key: receipt[key] for key in ("commit", "file", "passed", "archive_sha256", "plan_sha256")}
    summary["source"] = "saved_receipt" if reread else receipt.get("source", "execution")
    summary["coverage"] = receipt.get("coverage","declared_suite")
    checks = receipt["checks"]
    passed = sum(row["passed"] is True for row in checks)
    summary["check_counts"] = {"total": len(checks), "passed": passed, "failed": len(checks) - passed,
                               "with_screenshot": sum(bool(row.get("screenshot")) for row in checks)}
    if summary["coverage"]=="entry_smoke":
        summary["acceptance_note"]="仅验证候选入口；业务交互签收需统筹在整合分支提交 checks/frontend-acceptance.json。"
    if summary["coverage"] == "page_scope":
        summary["page_owner"] = receipt["page_owner"]
        summary["readback"] = {"receipt": summary["file"]}
        summary["acceptance_note"] = ("用本工具和 readback 参数补读本页回执。看步骤加 case_id，看原图加 screenshot_case。"
                                      "整合检查由统筹签收。")
    observations = {"expected", "viewport", "steps", "runtime"} if summary["coverage"] == "page_scope" else set()
    summary["checks"] = [
        {key: value for key, value in row.items()
         if key in ("id", "passed", "screenshot", "exit")
         or key in observations
         or (row.get("details") and key in ("details", "actual", "inventory_matches", "files_match"))
         or (not row["passed"] and key in ("definition", "definition_source", "expected", "viewport", "steps", "actual", "screenshot_error"))}
        for row in checks
    ]
    return json.dumps(summary, ensure_ascii=False)


_properties = REGISTRY["verify_frontend_candidate"].parameters["properties"]
_properties["probe"].update(deepcopy(PROBE_SCHEMA))
_properties["receipt"]["pattern"] = rf"^(?:{RECEIPT_PATH.pattern})?$"
