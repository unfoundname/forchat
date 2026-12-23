"""Resume summaries follow the restored tree even when many leaf tasks were interrupted."""
from forchat.primitives import Runtime, WorkflowDef
from forchat.primitives.store import EventLog
from forchat.providers import FakeProvider, tool_chunks


def test_resume_appends_status_note_after_existing_transcript(tmp_path):
    wf = WorkflowDef.from_dict({
        "name": "resume-prefix", "entry": "root", "workers": {
            "root": {"role": "Audit", "tools": ["report"]},
        },
    }, tmp_path)
    def done(summary):
        return tool_chunks([("report", {"verdict": "PASS", "summary": summary})])

    first = Runtime(wf, FakeProvider([done("original finding")]), tmp_path)
    try:
        worker = first.start("Audit one batch")
        previous = first.load_worker_state(worker.id)["messages"]
    finally:
        first.log.close()
    provider = FakeProvider([done("follow-up finding")])
    second = Runtime(wf, provider, tmp_path)
    try:
        result = second.auto_resume("Check another batch")
        messages = provider.seen[0]
        assert result.id == worker.id and result.delivery == 2
        assert messages[:len(previous)] == previous
        suffix = [m["content"] for m in messages[len(previous):] if m["role"] == "user"]
        assert any("历史运行" in text and "original finding" in text for text in suffix)
        assert any("Check another batch" in text for text in suffix)
    finally:
        second.log.close()


def test_root_recovers_branch_owners_and_interruption_counts(tmp_path):
    workflow = WorkflowDef.from_dict({
        "name": "team", "version": 1, "entry": "root", "limits": {},
        "workers": {
            "root": {"role": "Coordinator", "tools": ["spawn", "report"], "can_spawn": ["lead"]},
            "lead": {"role": "Team lead", "tools": ["spawn", "report"], "can_spawn": ["leaf"]},
            "leaf": {"role": "Implement", "tools": ["report"]},
        },
    }, tmp_path)
    log = EventLog(tmp_path)

    def record(wid, parent, template, summary=None):
        log.append("worker_created", worker_id=wid, parent=parent, template=template, task=f"task-{wid}")
        if summary:
            log.append("report", worker_id=wid, report={"summary": summary, "verdict": "PASS"})
            log.append("worker_done", worker_id=wid, status="done")

    record("r", None, "root", "Previous round")
    record("front", "r", "lead", "Front handoff")
    record("back", "r", "lead")
    record("old", "missing-parent", "lead", "Older handoff")
    for i in range(18):
        record(f"s-{i}", "front" if i < 15 else "back", "leaf")
    record("nested", "s-14", "leaf")
    record("orphan-leaf", "old", "leaf")
    log.close()

    provider = FakeProvider([tool_chunks([("report", {"verdict": "PASS", "summary": "Restored"})])])
    runtime = Runtime(workflow, provider, tmp_path)
    try:
        runtime.start("Continue")
        messages = provider.seen[0]
        assert "历史运行" not in messages[0]["content"]
        note, = [m["content"] for m in messages if m["role"] == "user" and "--- 历史运行" in m["content"]]
        history, interruptions = note.split("--- 上次运行中断")
        assert "Previous round" in history and "Front handoff" in history and "Older handoff" in history
        assert "front [lead] 下级中断 16 个" in interruptions
        assert "back [lead] 本实例中断，任务：task-back；下级中断 3 个" in interruptions
        assert "old [lead] 下级中断 1 个" in interruptions
        assert "task-s-" not in interruptions and "s-14 [leaf]" not in history
        assert "nested" in runtime.interrupted and "orphan-leaf" in runtime.workers
    finally:
        runtime.log.close()
