"""Recovery discovery: recent unfinished runs are resumable, finished runs are not."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat import __main__ as cli
from forchat.primitives.store import execution_lock
from forchat.recovery import recent_unfinished, recover_frontend_checks
from forchat.runs import HISTORY_ONLY_MARKER, HISTORY_ONLY_MESSAGE
from forchat.server_manager import RunManager


def _run_dir(root: Path, name: str, finished: bool) -> Path:
    run_dir = root / name
    run_dir.mkdir()
    (run_dir / "workflow.json").write_text("{}", encoding="utf-8")
    events = [{"type": "worker_started", "ts": time.time(), "worker_id": "n001-root", "template": "root"}]
    if finished:
        events.append({"type": "run_finished", "ts": time.time(), "status": "done"})
    (run_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )
    (run_dir / "state.json").write_text("{}", encoding="utf-8")
    return run_dir


def test_recent_unfinished() -> None:
    root = tmpdir() / "runs"
    root.mkdir(parents=True)
    active = _run_dir(root, "active-run", False)
    _run_dir(root, "finished-run", True)
    found = recent_unfinished(root, recent_seconds=3600)
    assert found == [active], found


def test_recover_latest_unfinished_phase_with_rotated_journal() -> None:
    root = tmpdir() / "runs"
    root.mkdir(parents=True)
    resumed = _run_dir(root, "resumed-run", True)
    journal = resumed / "events.jsonl"
    with journal.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"type": "run_resumed", "ts": time.time(), "root": "n001-root"}) + "\n")
    journal.rename(resumed / "events.1.jsonl")
    assert recent_unfinished(root) == [resumed]
    assert not journal.exists()
    if sys.platform == "win32":
        with execution_lock(resumed):
            assert not recent_unfinished(root)


def test_history_only_runs_are_visible_but_do_not_execute(tmp_path, monkeypatch, capsys):
    completed = _run_dir(tmp_path, "archived-finished", True)
    interrupted = _run_dir(tmp_path, "archived-interrupted", False)
    journal = interrupted / "events.jsonl"
    created = {"type": "worker_created", "ts": time.time() - 1, "worker_id": "n001-root", "template": "root"}
    journal.write_text(json.dumps(created) + "\n" + journal.read_text(encoding="utf-8"), encoding="utf-8")
    (interrupted / "frontend-acceptance.json").write_text("{}", encoding="utf-8")
    (interrupted / "workflow.json").write_text('{"entry":"frontend_recheck"}', encoding="utf-8")
    for path in (completed, interrupted):
        (path / HISTORY_ONLY_MARKER).touch()

    def unexpected_launch(*args, **kwargs):
        pytest.fail("a history-only run must not launch")

    manager = RunManager(tmp_path, tmp_path / "workflows", provider_factory=unexpected_launch)
    assert manager.status(completed.name)["status"] == "done"
    assert manager.status(interrupted.name)["status"] == "interrupted"
    assert manager.graph(interrupted.name, timeline=True) is not None
    with pytest.raises(ValueError, match=HISTORY_ONLY_MESSAGE):
        manager.resume(interrupted.name)
    assert recent_unfinished(tmp_path) == []
    monkeypatch.setattr(manager, "resume", unexpected_launch)
    monkeypatch.setattr("forchat.recovery.execution_lock_held", lambda path: False)
    assert recover_frontend_checks(manager) == []
    monkeypatch.setattr(cli, "connect_from_config", unexpected_launch)
    assert cli._resume(completed, None) == 2
    assert cli._resume_worker(interrupted, "n001-root") == 2
    assert capsys.readouterr().out.count(HISTORY_ONLY_MESSAGE) == 2


def main() -> int:
    return run("恢复扫描自检", [
        ("只恢复未完成 run", test_recent_unfinished),
        ("分段日志识别未完成的续跑", test_recover_latest_unfinished_phase_with_rotated_journal),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
