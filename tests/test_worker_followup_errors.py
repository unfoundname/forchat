"""Failure propagation across an already reserved later delivery."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir
from test_worker_followup import _close, _held_runtime, _report, _workflow

from forchat.primitives import Runtime
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def test_hook_error_settles_later_reserved_delivery():
    runtime, root, child, release_first, _ = _held_runtime()
    entered, release_second = threading.Event(), threading.Event()
    previous = runtime._run_hooks

    def hooks(worker, when):
        if worker.id == child.id and worker.delivery == 2 and when == "on_done":
            entered.set()
            assert release_second.wait(5)
            raise RuntimeError("delivery two hook failed")
        previous(worker, when)

    runtime._run_hooks = hooks
    try:
        assert runtime.post_message(child.id, "repair first", sender=root.id)
        second = runtime._futures[child.id]
        release_first.set()
        assert entered.wait(5)
        assert runtime.post_message(child.id, "repair after hook", sender=root.id)
        third = runtime._futures[child.id]
        release_second.set()
        third.result(timeout=5)
        assert second.done() and third.done() and not runtime._followups
        assert child.delivery == 2 and child.status == "interrupted" and child.report is None
    finally:
        release_first.set()
        release_second.set()
        _close(runtime)


def _check_text_only_followup(*, resumes_work):
    parent = TemplateResponder({"root": [
        tool_chunks([("spawn", {"template": "child", "task": "first", "wait": True})]),
        tool_chunks([("send_worker", {"worker_id": "n002-child", "message": "write the revised fact"})]),
        tool_chunks([("wait_workers", {"worker_ids": ["n002-child"]})]),
        _report("parent complete"),
    ]})
    child_round = 0

    def respond(messages):
        nonlocal child_round
        if "模板 root" in messages[0]["content"]:
            return parent(messages)
        child_round += 1
        if child_round == 1:
            return _report("initial handoff")
        if child_round == 2 or not resumes_work:
            return [{"choices": [{"delta": {"content": "The revised work is still pending."}, "finish_reason": "stop"}]}]
        if child_round == 3:
            if "当前续派任务" not in messages[-1]["content"]:
                return _report("no work after the report-only nudge", "FAIL")
            return tool_chunks([("write_fact", {"name": "revision", "content": "complete"})])
        return _report("new work complete")

    runtime = Runtime(_workflow(), FakeProvider(respond), tmpdir())
    try:
        runtime.start("deliver two revisions")
        child = runtime.workers["n002-child"]
        retries = runtime.log.query(type="report_retry", worker_id=child.id)
        assert child.delivery == 2 and len(runtime.workers) == 2
        if resumes_work:
            assert child.report.verdict == "PASS"
            assert runtime.load_facts(child.id)["revision"] == "complete"
            assert len(retries) == 1 and retries[0]["continue_delivery"]
        else:
            assert child.status == "failed" and "revision" not in runtime.load_facts(child.id)
            assert [entry["continue_delivery"] for entry in retries] == [True, False]
    finally:
        _close(runtime)


def test_text_only_first_followup_round_can_continue_work():
    _check_text_only_followup(resumes_work=True)


def test_repeated_text_only_followup_is_bounded():
    _check_text_only_followup(resumes_work=False)


if __name__ == "__main__":
    raise SystemExit(run("worker 续派异常自检", [
        ("hook异常结清后继交付", test_hook_error_settles_later_reserved_delivery),
        ("续派首轮没有工具调用时仍可开始工作", test_text_only_first_followup_round_can_continue_work),
        ("续派连续没有工具调用时有重试上限", test_repeated_text_only_followup_is_bounded),
    ]))
