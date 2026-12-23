"""One receipt for authorization, tool transport and the operation's own result."""

from __future__ import annotations

import re

from ..command_result import delivery_succeeded
from ..secrets_runtime import redact_secrets
from ..tool_output import safe_value
from .git_args import git_failure
from .runtime_tool_pipeline import capture_outcome, nested_fields, record_rejection
from .tool_context import result_reference


def record_tool_result(
    runtime,
    worker,
    name,
    result,
    *,
    call_id=None,
    public=None,
    rejection=None,
    delivery_command=None,
    command_status=None,
    check_items=None,
    refusal=None,
    returned=False,
    value=None,
):
    from ..tool_outcomes import check_observation, outcome_fields

    # All receipt paths, including validation failures and host-generated notes, converge here.
    result = redact_secrets(result)
    if rejection:
        record_rejection(runtime, worker, name, call_id, rejection, result)
    disk_problem = runtime._enforce_disk_budget()
    if disk_problem:
        return disk_problem
    # Browser/extension strings may carry UTF-16 code units instead of scalar values.
    # Repair at the handoff so the journal and the next model request see identical text.
    if re.search(r"[\ud800-\udfff]", result):
        result = result.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le", errors="replace")
    status: dict = {"passed": False} if rejection or (name == "git" and git_failure(result)) else {}
    if command_status:
        status.update(command_status)
    if delivery_command:
        status.update(
            delivery_command=delivery_command,
            passed=delivery_succeeded(delivery_command),
        )
    if name == "page_interact":
        result = runtime._capture_result(worker, result, status)
    if public and public != name:
        status["operation"] = name
    if refusal or rejection:
        status["refusal"] = refusal or ("invalid" if rejection.startswith("invalid") else "denied")
    if observed := check_observation(check_items):
        status["check_observation"] = observed
    status.update(nested_fields(worker))
    status.update(outcome_fields(public or name, {}, {**status, "result": result}))
    if returned and status["tool_execution"] == "unknown" and name not in ("bash", "run_checks"):
        # A completed extension call proves the transport worked, not that a business assertion passed.
        status["tool_execution"] = "ok"
    if check_items is not None:
        value = {"checks": check_items, "outcome": status.get("check_observation")}
    if command_status is not None:
        value = {**(value or {}), **command_status}
    if delivery_command is not None:
        value = {**(value or {}), "delivery": delivery_command}
    if name == "page_interact" and status.get("rendered"):
        value = {"rendered": status["rendered"]}
    if value is not None:
        status["value"] = safe_value(value)
    if status["tool_execution"] in ("invalid", "denied", "failed"):
        status["error_code"] = rejection or status["action_result"]
    if ref := result_reference(worker, public or name, result, status):
        status["result_ref"] = ref
    capture_outcome(worker, call_id, status)
    runtime.log.append(
        "tool_result",
        worker_id=worker.id,
        delivery=worker.delivery,
        tool=public or name,
        tool_call_id=call_id,
        **status,
        result=result,
    )
    return result
