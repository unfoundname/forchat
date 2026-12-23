"""Remote lease attempts must collect only their own worker process output."""
import json
from io import StringIO
from pathlib import Path

import pytest

from forchat import remote_agent
from forchat.remote_queue import RemoteQueue


class Child:
    def __init__(self, finish):
        self.stdin = StringIO()
        self.finish = finish

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stdin.close()

    def poll(self):
        return 0

    def communicate(self):
        payload = json.loads(self.stdin.getvalue())
        self.finish(Path(payload["result_path"]))
        return "", ""


def test_replacement_with_no_output_does_not_publish_the_old_lease_result(tmp_path, monkeypatch):
    queue = RemoteQueue(tmp_path / "remote")
    assert queue.submit("same-task", {"worker": {"id": "same-task"}})
    args = ["--queue", str(queue.root), "--agent-id", "same-agent", "--once"]
    paths = []
    stale = {"status": "done", "report": {"summary": "previous attempt"}}

    def first_finishes(path):
        paths.append(path)
        path.write_text(json.dumps(stale), encoding="utf-8")
        assert queue.requeue("same-task")
        assert remote_agent.main(args) == 0
        assert json.loads(path.read_text(encoding="utf-8")) == stale

    children = iter([Child(first_finishes), Child(paths.append)])
    monkeypatch.setattr(remote_agent.exec_mod, "spawn", lambda *args, **kwargs: next(children))

    assert remote_agent.main(args) == 0

    result = queue.result("same-task")
    assert result is not None and result["status"] == "failed"
    assert paths[0].parent != paths[1].parent
    assert not any(path.exists() or path.parent.exists() for path in paths)


def test_staging_is_removed_when_the_child_input_pipe_fails(tmp_path, monkeypatch):
    queue = RemoteQueue(tmp_path / "remote")
    assert queue.submit("task", {})
    task_id, payload, token = queue.lease("agent")
    stages = []

    class BrokenInput(StringIO):
        def flush(self):
            command = json.loads(self.getvalue())
            result = Path(command["result_path"])
            stages.append(result.parent)
            result.with_suffix(".json.tmp").write_text("unfinished output", encoding="utf-8")
            raise BrokenPipeError("child no longer accepts input")

    class BrokenChild(Child):
        killed = False

        def poll(self):
            return -1 if self.killed else None

        def kill(self):
            self.killed = True

    child = BrokenChild(None)
    child.stdin = BrokenInput()
    monkeypatch.setattr(remote_agent.exec_mod, "spawn", lambda *args, **kwargs: child)

    with pytest.raises(BrokenPipeError):
        remote_agent._run_task(task_id, payload, queue, "agent", token)

    stage, = stages
    assert child.killed and child.stdin.closed
    assert not stage.exists()
    assert queue.result(task_id) is None
