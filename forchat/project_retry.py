"""Keep project repair tied to approved input and ordinary gated submission."""
from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path

from .atomic_file import write_atomic_text
from .project_task_input import freeze_task_input
from .run_batch import RunBatch
from .run_history import TIMEOUT_DETAIL, recorded_run_status

_RUN_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,119}\Z")
_REQUEST_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,47}\Z")
RETRYABLE = frozenset(("cancelled", "failed", "interrupted", "killed", "partial", "rejected"))


def _attempt_path(directory: Path, run_id: str) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("运行 ID 无效")
    return directory / "attempts" / f"{run_id}.json"


def read_attempt(directory: Path, project_id: str, run_id: str) -> dict:
    try:
        saved = json.loads(_attempt_path(directory, run_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    if isinstance(saved, dict) and saved.get("project_id") == project_id and saved.get("run_id") == run_id:
        return saved
    return {}


def save_attempt(directory, project_id, run_id, goal, title, task_input, retry_of,
                 *, pinned_base=None, workflow_id=None, prepared_sha256=None, workflow_sha256=None,
                 base_run_id=None, base_sha256=None, part_id=None, part_name=None) -> None:
    attempt = {"project_id": project_id, "run_id": run_id, "goal": goal, "title": title,
               "task_input": task_input, "retry_of": retry_of, "pinned_base": pinned_base, "workflow_id": workflow_id}
    if prepared_sha256 is not None:
        attempt["prepared_sha256"] = prepared_sha256
    if workflow_sha256 is not None:
        attempt["workflow_sha256"] = workflow_sha256
    if base_sha256 is not None:
        attempt["base_run_id"] = base_run_id
        attempt["base_sha256"] = base_sha256
    if part_id is not None:
        attempt["part_id"], attempt["part_name"] = part_id, part_name
    write_atomic_text(_attempt_path(directory, run_id), json.dumps(attempt, ensure_ascii=False))


def record_rejection(directory, project_id, run_id, reason) -> None:
    attempt = {**read_attempt(directory, project_id, run_id), "project_id": project_id,
               "run_id": run_id, "rejection": reason}
    write_atomic_text(_attempt_path(directory, run_id), json.dumps(attempt, ensure_ascii=False))


def project_run_retryable(state: dict, run_id: str, status: str, attempt: dict) -> bool:
    latest = state.get("last_rejection") or {}
    return bool(attempt.get("rejection") or latest.get("run_id") == run_id or status in RETRYABLE)


def _rejection_reason(state: dict, run_id: str, attempt: dict) -> str | None:
    latest = state.get("last_rejection") or {}
    return attempt.get("rejection") or (latest.get("reason") if latest.get("run_id") == run_id else None)


def batch_archive_result(tasks, project_id: str, batch: dict, run_id: str, *, latest: bool,
                         recover: bool = False) -> dict | None:
    batch_id = RunBatch.batch_for_run(run_id)
    manifest_sha256 = batch.get("manifest_sha256")
    if not batch_id or batch_id != batch.get("id") or not manifest_sha256:
        return None
    directory = tasks._directory(project_id)
    state = tasks._state(directory)
    if not state or state.get("dot_batch_id") != batch_id or state.get("dot_manifest_sha256") != manifest_sha256:
        return None
    if recover:
        state = tasks._resolve_batch_start(directory, state) or state
    checked = state.get("batch_checked_run_id") == run_id
    if checked and (head := state.get("accepted_run_id")):
        version = next((row for row in tasks._version_history(directory, state) if row["run_id"] == run_id), None)
        if version is not None or head == run_id:
            version = version or {}
            artifacts = [entry["path"].removeprefix("workspace/") for entry in version.get("artifacts", [])
                         if entry["path"].startswith(("workspace/", "artifacts/"))]
            result = {"status": "done", "verdict": "PASS", "artifacts": artifacts}
            if proof := version.get("publication"):
                result["proof"] = proof
            return result
    if not latest or checked:
        if reason := _rejection_reason(state, run_id, read_attempt(directory, project_id, run_id)):
            return {"status": "failed", "error": reason}
    if recover and not (state.get("source") or state.get("accepted_run_id")):
        if checked:
            return {"status": "failed", "error": "项目版本未通过归档核验。"}
        return {"status": "pending"}
    return None


def initial_base_unavailable(expected_empty_base: bool, accepted_run_id: str | None) -> bool:
    return bool(expected_empty_base and accepted_run_id)


def annotate_project_runs(tasks, project: dict, binding: dict) -> None:
    project_id = project["id"]
    directory = tasks._directory(project_id)
    state = tasks._state(directory)
    if not state or not state.get("session_id"):
        return
    for record in project["runs"]:
        if record.get("sessionId") != state["session_id"]:
            continue
        run_id = record["id"]
        attempt = read_attempt(directory, project_id, run_id)
        if record["status"] == "done" and binding.get("active_run_id") == run_id:
            record["status"] = "pending"
        current=binding.get("active_run_id")==run_id or any(v.get("run_id")==run_id for v in state.get("versions",[]))
        rejection = None if current else _rejection_reason(binding, run_id, attempt)
        if (record.get("outcome") in ("balance_required", "network_interrupted") and (binding.get("last_rejection") or {}).get("run_id")==run_id
                and not binding.get("active_run_id") and (attempt.get("pinned_base")or {}).get("base_mode")=="working-directory"):
            record["canResume"]=True
            rejection = ("模型连接中断。恢复后可从原工作树继续，已合入的结果会保留。"
                         if record["outcome"] == "network_interrupted" else
                         "模型余额不足。补足余额后可从原工作树继续，已合入的结果会保留。")
        if record.get("outcome") == "wall_clock" and not current:
            rejection = TIMEOUT_DETAIL
        if rejection:
            record["failureReason"] = rejection
            if record["status"] == "done":
                record["status"] = "rejected"
        if link := attempt.get("retry_of"):
            record["retryOf"] = link
        if part_id := attempt.get("part_id"):
            record["partId"], record["partName"] = part_id, attempt.get("part_name") or part_id
        source = attempt.get("task_input")
        if isinstance(source, dict) and source.get("work_id"):
            record["workId"] = source["work_id"]
            record.update({k: source[k] for k in ("revisionOf", "parentWork") if k in source})
        if isinstance(source, dict) and isinstance(source.get("session_id"), str) and isinstance(source.get("message_id"), str):
            record["taskSource"] = {"sessionId": source["session_id"], "messageId": source["message_id"]}
        pinned = attempt.get("pinned_base")
        wants_initial_base = isinstance(pinned, dict) and pinned.get("expected_empty_base") is True
        unavailable_base = initial_base_unavailable(wants_initial_base, binding.get("accepted_run_id"))
        record["canRetry"] = not current and not unavailable_base and project_run_retryable(
            state, run_id, record["status"], attempt,
        )


def retry_project_run(tasks, project_id: str, run_id: str, *, feedback: str, request_id: str) -> dict:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("运行 ID 无效")
    if (not isinstance(feedback, str) or len(feedback) > 2000
            or not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id)):
        raise ValueError("无效的重试请求或补充要求过长")
    key = sha256(f"{run_id}:{request_id}".encode()).hexdigest()
    if batch_id := RunBatch.batch_for_run(run_id):
        project = next((item for item in tasks.sessions.list_projects() if item["id"] == project_id), None)
        if project is None:
            raise LookupError("此项目没有这条批次运行记录")
        if project.get("archived"):
            raise ValueError("请先恢复已归档的项目")
        if feedback.strip():
            raise ValueError("批次重试沿用已冻结的输入。要修改要求，请创建项目任务。")
        batch = RunBatch(tasks.manager).retry(batch_id, project_id, expected_run_id=run_id, request_id=key)
        item = next(item for item in batch["projects"] if item["id"] == project_id)
        attempt = next(attempt for attempt in item["attempts"] if attempt.get("retry_request_id") == key)
        return {"id": attempt["run_id"], "status": attempt["status"], "retry_of": run_id}
    directory = tasks._directory(project_id)
    with tasks._locks[project_id]:
        state = tasks._state(directory)
        session = tasks.sessions.get(state.get("session_id", ""), materialize_messages=False) if state else None
        if not session or session["project_id"] != project_id or run_id not in session["run_ids"]:
            raise LookupError("此项目没有这条维护运行记录")
        attempt = read_attempt(directory, project_id, run_id)
        status = tasks.manager.status(run_id) or {}
        # The submit transaction checks committed version history. A prepared proof
        # can remain on disk after the archive was rejected.
        if (status.get("alive") or state.get("accepted_run_id") == run_id
                or not project_run_retryable(state, run_id, recorded_run_status(status), attempt)):
            raise ValueError("只有未验收通过的已结束维护任务可以重试")
        goal = attempt.get("goal")
        title = attempt.get("title")
        provenance = attempt.get("task_input")
        if not goal:
            previous = next((brief for brief in session["briefs"] if brief.get("run_id") == run_id), {})
            goal, title = previous.get("body"), previous.get("title")
            legacy_attachment = any(key.startswith("m-") and entry.get("id") == run_id
                                    for key, entry in state.get("requests", {}).items())
            if legacy_attachment:
                raise ValueError("这条旧运行缺少原始附件交接记录，请从来源会话重新提交")
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("找不到原始任务，请从项目页重新提交")
        if feedback.strip():
            goal = f"{goal.strip()}\n\n本轮补充要求：{feedback.strip()}"
        prepare = None
        if isinstance(provenance, dict) and "session_id" in provenance:
            def prepare(destination):
                return freeze_task_input(tasks.sessions, provenance["session_id"], provenance["message_id"],
                                         goal, destination, attachment_ids=provenance["attachment_ids"],
                                         handoff_id=f"retry-{request_id}", reuse_confirmed_input=True)

        pinned_base = attempt.get("pinned_base") or {}
        original_request = next(
            (entry for entry in state.get("requests", {}).values() if entry.get("id") == run_id), {},
        )
        initial_base = pinned_base.get("expected_empty_base") is True
        resolved_base = attempt.get("base_run_id", original_request.get("base_run_id"))
        if resolved_base and not initial_base and not pinned_base.get("base_run_id"):
            pinned_base = {**pinned_base, "base_run_id": resolved_base}
        live = pinned_base.get("base_mode") == "working-directory"
        expected_base_sha256 = (attempt.get("base_sha256", original_request.get("base_sha256"))
                                if initial_base and not live else None)
        # Keep the explicit action id stable for retry after a dropped HTTP response.
        result = tasks.submit(project_id, goal, title=f"修复 · {title or goal}"[:200], prepare=prepare,
                              request_id=f"repair:{key}", task_input=provenance, retry_of=run_id,
                              workflow_id=attempt.get("workflow_id"), expected_base_sha256=expected_base_sha256,
                              part_id=attempt.get("part_id"), **pinned_base)
        return {**result, "retry_of": run_id}
