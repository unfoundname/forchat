"""Routine notes and blocking messages have different scheduling requirements."""
from __future__ import annotations

import shutil
from concurrent.futures import Future, ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier, Event

import pytest
from test_requirement_plan import _specs, _workflow

from forchat.atomic_file import native_path
from forchat.input_snapshot import freeze_input_tree, tree_sha256
from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="Git worktrees required")


def test_initialize_snapshot_in_a_deep_project_can_commit_a_pinned_attachment(tmp_path):
    directory = tmp_path / ("x" * max(8, 205 - len(str(tmp_path))))
    item = Path("forchat-input") / "task-local-confirmation" / ("attachment-" + "1"*32 + ".png")
    image = Path(native_path(directory / item))
    image.parent.mkdir(parents=True)
    image.write_bytes(b"test attachment")
    initialize_snapshot_repository(directory)
    commit = git_at(directory, "show", "HEAD:" + item.as_posix(), timeout=15)
    assert commit.returncode == 0 and commit.stdout == "test attachment"
    archived = tmp_path / "archived"
    digest = freeze_input_tree(directory, archived, ignore=shutil.ignore_patterns(".git"))
    assert (archived / item).read_bytes() == image.read_bytes()
    assert digest == tree_sha256(archived)


def test_nested_worktree_preserves_long_input_hash_and_preloaded_reading(tmp_path):
    from forchat.primitives.workspace import (
        check_declared_paths,
        dispatch_readings,
        load_pinned_json,
    )
    path = (Path("forchat-input") / ("part-" * 21) / ("nested-" * 15) / ("input-" * 9 + ".json")).as_posix()
    file = Path(native_path(tmp_path / path))
    file.parent.mkdir(parents=True)
    raw = b'{"feature": "review"}'
    file.write_bytes(raw)
    pin = {"path": path, "sha256": sha256(raw).hexdigest()}
    assert check_declared_paths(tmp_path, [pin], None, []) is None
    assert dispatch_readings(tmp_path, [path], None, [], [])[path]["text"] == raw.decode()
    assert load_pinned_json(tmp_path, pin, None, []) == ({"feature": "review"}, path, pin["sha256"])
    assert check_declared_paths(tmp_path, [path], None, [], write_tools=("edit_file",)) is None
    file.write_bytes(b'{}')
    assert "sha256" in check_declared_paths(tmp_path, [pin], None, [])[1]
    assert check_declared_paths(tmp_path, ["../outside.txt"], None, [])[0] == "../outside.txt"


def test_workers_break_a_wait_cycle_and_do_not_release_unfinished_artifacts(tmp_path):
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path / "run", external_tools=build())
    parent = rt._create_worker("root", "Own", None, 0)
    participants = [rt._create_worker("work", f"Part {i}", parent, 1) for i in range(3)]
    together = Barrier(len(participants), timeout=3)
    for item in participants:
        item.status = "running"
        rt._futures[item.id] = Future()

    def join(i):
        who, target = participants[i], participants[(i + 1) % len(participants)]
        together.wait()
        text = rt._tool_wait_workers(who, rt.wf.workers["work"], {
            "worker_ids": [target.id], "merge": False, "timeout_seconds": 1.5})
        who.status = "done"
        rt._futures[who.id].set_result(None)
        return text

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(join, range(3)))
        assert sum("循环等待" in r for r in responses) == 1, responses
        assert not any("等待时长已到" in r for r in responses)
        assert not rt.log.query(type="slice_merged") and not rt.log.query(type="checks_result")
        assert not rt.log.query(type="report")
    finally:
        rt.scheduler.shutdown()
        rt.log.close()

def test_progress_is_delivered_but_only_a_request_for_help_interrupts_an_open_join(tmp_path):
    acknowledged = Event()
    observed = {}
    order = []
    done = tool_chunks([("report", {"verdict": "FAIL", "summary": "End of test"})])

    def respond(messages):
        system = messages[0]["content"]
        who = "root" if "你的 worker id 是 n001-root" in system else "worker"
        log = [message["content"] for message in messages if message["role"] == "tool"]
        if who == "root":
            if not log:
                return tool_chunks([("dispatch", {"children": [{"task": "topic", "acceptance_cases": ["topic"]}],
                                                 "wait": True})])
            if len(log) == 1:
                observed["first"] = "\n".join(str(m["content"]) for m in messages if m["role"] == "user")
                acknowledged.set()
                return tool_chunks([("wait", {"until": "all"})])
            if len(log) == 2:
                observed["second"] = "\n".join(str(m["content"]) for m in messages if m["role"] == "user")
            return done
        if not log:
            return tool_chunks([("send", {"worker_id": "n001-root", "message": "routine update", "progress_only": True})])
        if len(log) == 1:
            order.append(acknowledged.wait(0.35))
            return tool_chunks([("send", {"worker_id": "n001-root", "message": "resolve dependency"})])
        if len(log) == 2:
            order.append(acknowledged.wait(4))
        return done

    project = tmp_path / "project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    rt = Runtime(_workflow(), FakeProvider(respond), tmp_path / "run", workspace=RunWorkspace.at(project),
                 external_tools=build(), worktree_factory=GitWorktreeFactory(project, project / ".worktrees" / "r"))
    try:
        rt.start("Check project")
        assert order == [False, True]
        assert "routine update" in observed["first"] and "resolve dependency" in observed["first"]
        assert observed["second"].count("routine update") == 1
        assert not rt.log.query(type="user_steering")
        assert [e["kind"] for e in rt.log.query(type="worker_message_queued")] == ["progress", "message"]
    finally:
        acknowledged.set()
        rt.log.close()


def test_default_send_uses_latest_delivery_but_stale_explicit_version_cannot_reopen_it(tmp_path):
    from test_requirement_coordinator import _run
    stop = ("report", {"summary": "Requested evidence missing", "verdict": "FAIL"})
    send = {"worker_id": "n002-work", "message": "Check the updated fixture in your worktree."}
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "task", "acceptance_cases": ["case"]}], "wait": True})],
            [("send", send)], [("wait", {})],
            [("send", {**send, "after_delivery": 1})],
            [("send", {**send, "progress_only": True})], [stop]],
        "n002-work": [[stop], [stop]],
    })
    try:
        assert rt.workers["n002-work"].delivery == 2
        assert len(rt.log.query(type="worker_followup_requested")) == 1
        messages = [e["result"] for e in rt.log.query(type="tool_result", worker_id=root.id)
                    if e.get("tool") == "send"]
        assert "第 2 轮" in messages[0] and "当前第 2 轮" in messages[1] and "未唤醒或续派" in messages[2]
        assert "progress_only" in _specs(rt, root)["send"]["properties"]
    finally:
        rt.log.close()
