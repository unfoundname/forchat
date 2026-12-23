"""Desktop project tasks inherit the independently accepted project workspace."""
import json
import shutil
import sys
import time
from pathlib import Path
from urllib.request import urlopen

import pytest

from forchat import project_tasks, project_versions
from forchat.primitives.run_delivery import run_report_stamp
from forchat.project_preview import ProjectPreviews
from forchat.project_retry import annotate_project_runs
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def _report(verdict):
    return tool_chunks([("report", {"verdict": verdict, "summary": verdict})])


def _spawn(template):
    return tool_chunks([("spawn", {"template": template, "task": f"Run {template}.", "wait": True})])


def _edit(before, after):
    return tool_chunks([("edit_file", {"path": "reading.txt", "old_string": before, "new_string": after})])


def _wait(manager, run):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        status = manager.status(run["id"])
        if status and not status.get("alive"):
            return status
        time.sleep(0.02)
    raise AssertionError(f"Run did not finish: {run['id']}")


def test_archive_uses_report_published_during_recovery(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    check_report = project_versions.current_run_report
    published = run / "report.md"
    published_report = []

    def observe(run_dir, completion, **kwargs):
        report = check_report(run_dir, completion, **kwargs)
        if not published.exists():
            content = f"# Run Report\n{run_report_stamp(completion)}\n\nFinal report\n"
            published_report.append(content)
            published.write_text(content, encoding="utf-8")
        return report

    monkeypatch.setattr(project_versions, "current_run_report", observe)
    records = project_versions.freeze_version_evidence(tmp_path, run, {}, finished_at=time.time())
    assert [entry["path"] for entry in records] == ["report.md"]
    assert (tmp_path / "evidence" / run.name / "report.md").read_text(encoding="utf-8") == published_report[0]


@pytest.mark.parametrize("live_workspace_changed", [False, True], ids=["retired-workspace", "changed-workspace"])
def test_same_project_forks_the_latest_accepted_snapshot_after_failed_attempt(tmp_path, monkeypatch,
                                                                              live_workspace_changed):
    package = tmp_path / "project-maintenance"
    package.mkdir()
    (package / "workflow.json").write_text(json.dumps({
        "name": package.name, "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Coordinate.", "tools": ["spawn", "report"],
                     "can_spawn": ["execute", "review"], "required_review": "review"},
            "execute": {"role": "Edit the project.", "tools": ["edit_file", "report"]},
            "review": {"role": "Independently review.", "tools": ["run_checks", "report"]},
        },
    }), encoding="utf-8")
    source = tmp_path / "library"
    source.mkdir()
    (source / "reading.txt").write_text("original", encoding="utf-8")
    (source / ".env").write_text("private", encoding="utf-8")
    (source / "verify.py").write_text(
        "from pathlib import Path\nassert Path('reading.txt').read_text() == 'continued'\n", encoding="utf-8",
    )
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["reading.txt"]}
    checked_review = tool_chunks([("spawn", {"template": "review", "task": "Check the candidate.", "wait": True,
                                             "check_scope": scope})])
    checked_report = tool_chunks([("run_checks", scope), ("report", {"verdict": "PASS", "summary": "Checked.",
                                                                      "include_check_receipt": True})])
    review_rounds = [("PASS", _spawn("review")), ("FAIL", _spawn("review")), ("PASS", checked_review),
                     ("PASS", _spawn("review")), ("PASS", _spawn("review"))]
    responder = TemplateResponder({
        "lead": [item for result, review in review_rounds
                 for item in (_spawn("execute"), review, _report(result))],
        "execute": [_edit("original", "accepted"), _report("PASS"),
                    _edit("accepted", "rejected"), _report("PASS"),
                    _edit("accepted", "continued"), _report("PASS"),
                    _edit("accepted", "reworked from v1"), _report("PASS"),
                    _edit("reworked from v1", "continued from v3"), _report("PASS")],
        "review": [_report("PASS"), _report("FAIL"), checked_report, _report("PASS"), _report("PASS")],
    })
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: FakeProvider(responder),
                         external_tools_factory=build, use_worktrees=True)
    store = SessionStore(tmp_path / "sessions")
    project = store.create_project("图书馆")
    tasks = ProjectTasks(manager, store)
    tasks.bind(project["id"], str(source))
    tasks.bind(project["id"], str(source))

    def prepare(seed):
        (seed / "source.png").write_bytes(b"original image")
        return "Only approved requirement. Read source.png."

    # Simulate loss of the initial run link and shutdown after the terminal event,
    # before the report and project result have been persisted.
    with monkeypatch.context() as interrupted:
        interrupted.setattr(tasks, "_finish", lambda *_: None)
        interrupted.setattr(tasks.sessions, "attach_run", lambda *_, **__: None)
        interrupted.setattr("forchat.run_report.write_run_report", lambda *_: None)
        one = tasks.submit(project["id"], "First", prepare=prepare, request_id="dot-message")
        assert _wait(manager, one)["status"] == "done"
    assert not (Path(one["run_dir"]) / "report.md").exists()
    restarted = ProjectTasks(manager, SessionStore(store.root))
    binding = restarted.binding(project["id"])
    linked = restarted.sessions.get(one["session_id"])
    assert linked["run_ids"] == [one["id"]]
    assert [(brief["run_id"], brief["title"]) for brief in linked["briefs"]] == [(one["id"], "First")]
    assert restarted.submit(project["id"], "Repeated response", request_id="dot-message")["id"] == one["id"]
    assert binding["accepted_run_id"] == one["id"]
    assert binding["accepted_reviewer_id"].endswith("-review")
    assert binding["active_run_id"] is None
    assert one["base_run_id"] is None
    first_version, = tasks.versions(project["id"])
    assert first_version["number"] == 1
    assert first_version["run_id"] == one["id"]
    assert first_version["accepted_sha256"] == binding["accepted_sha256"]
    snapshot, proof = tasks.accepted_version(project["id"], one["id"])
    assert proof == first_version
    assert (snapshot / "reading.txt").read_text(encoding="utf-8") == "accepted"
    previews = ProjectPreviews(store, tasks)
    version, = previews.inventory(project["id"])["versions"]
    assert version["title"] == "v1"
    assert version["canPreview"] is False
    assert version["report"]["url"].endswith(f"{one['id']}/artifacts/0")
    report = previews.catalog.artifact_for_version(project["id"], one["id"], 0)
    assert report is not None and report.sha256
    original_report = report.path.read_bytes()
    assert b"- verdict: `PASS`" in original_report
    first_workspace = Path(one["run_dir"]) / "workspace"
    assert not (first_workspace / ".env").exists()
    assert (first_workspace / "source.png").read_bytes() == b"original image"
    (first_workspace / "reading.txt").write_text("revised outside acceptance", encoding="utf-8")
    (first_workspace.parent / "report.md").write_text("revised run report", encoding="utf-8")
    assert report.path.read_bytes() == original_report

    tasks = restarted
    with monkeypatch.context() as interrupted:
        interrupted.setattr(tasks, "_finish", lambda *_: None)
        interrupted.setattr(tasks.sessions, "attach_run", lambda *_, **__: None)
        failed = tasks.submit(project["id"], "Fail review", request_id="fail-review")
        _wait(manager, failed)
    retried = tasks.submit(project["id"], "Replay the same request", request_id="fail-review")
    assert retried["id"] == failed["id"]
    assert failed["id"] in tasks.sessions.get(failed["session_id"])["run_ids"]
    assert tasks.binding(project["id"])["accepted_run_id"] == one["id"]
    assert tasks.binding(project["id"])["last_rejection"]["run_id"] == failed["id"]
    assert tasks.versions(project["id"]) == [first_version]
    assert (Path(failed["run_dir"]) / "workspace" / "reading.txt").read_text(encoding="utf-8") == "rejected"

    with monkeypatch.context() as isolated:
        isolated.setattr(manager, "_dispatch_runs", lambda: None)
        queued = tasks.submit(project["id"], "Queued attempt")
        assert tasks.binding(project["id"])["active_run_id"] == queued["id"]
        assert manager.stop(queued["id"]) == 1
        cancelled = tasks.binding(project["id"])
        assert cancelled["active_run_id"] is None
        assert cancelled["accepted_run_id"] == one["id"]
        assert cancelled["last_rejection"]["reason"] == "任务已取消，保留上次验收版本"

    original_graph = manager.graph

    def cached_before_report(*args, **kwargs):
        graph = original_graph(*args, **kwargs)
        if graph and "delivery" in graph:
            return {**graph, "delivery": {**graph["delivery"], "report_file": None}}
        return graph

    with monkeypatch.context() as stale_cache:
        stale_cache.setattr(manager, "graph", cached_before_report)
        clock = [10.0]
        stale_cache.setattr("forchat.project_tasks.monotonic", lambda: clock[0])
        archive_attempts = []

        def archive_unavailable(*args, **kwargs):
            archive_attempts.append(args[1].name)
            raise PermissionError("temporary report archive failure")

        with monkeypatch.context() as unavailable:
            unavailable.setattr(project_versions, "freeze_version_evidence", archive_unavailable)
            two = tasks.submit(project["id"], "Continue from accepted v1", base_run_id=one["id"])
            assert _wait(manager, two)["status"] == "done"
            pending = tasks._state(tasks._directory(project["id"]))
            assert pending["active_run_id"] == two["id"]
            assert pending["accepted_run_id"] == one["id"]
            assert pending["last_rejection"] != {"run_id": two["id"], "reason": "temporary report archive failure"}
            assert (tasks._directory(project["id"]) / "versions" / two["id"] / "reading.txt").is_file()
            assert tasks.versions(project["id"]) == [first_version]
            binding_pending = tasks.binding(project["id"])
            record = {"id": two["id"], "sessionId": two["session_id"], "status": "done"}
            annotate_project_runs(tasks, {"id": project["id"], "runs": [record]}, binding_pending)
            assert record["status"] == "pending" and not record["canRetry"]
            with pytest.raises(RuntimeError, match="等待重新归档"):
                tasks.submit(project["id"], "Do not launch another run during archival")
            assert archive_attempts == [two["id"]]
        clock[0] += 6
        original_write = project_tasks._write

        def binding_unavailable(path, new_state):
            if path.name == "binding.json" and new_state.get("accepted_run_id") == two["id"]:
                raise OSError("temporarily cannot store the binding")
            original_write(path, new_state)

        with monkeypatch.context() as unavailable:
            unavailable.setattr(project_tasks, "_write", binding_unavailable)
            assert tasks.binding(project["id"])["accepted_run_id"] == one["id"]
            assert (Path(two["run_dir"]) / "project-version.json").is_file()
            assert tasks.versions(project["id"]) == [first_version]
        clock[0] += 6
        work = Path(two["run_dir"]) / "workspace"
        moved = None if live_workspace_changed else work.rename(work.with_name("work-copy-retired"))
        try:
            directory = tasks._directory(project["id"])
            run = Path(two["run_dir"])
            recorded = json.loads((run / "project-version.json").read_text(encoding="utf-8"))
            proof = {"reviewer": recorded["reviewer_id"], "expected": recorded["candidate_files"],
                     "number": 2, "finished_at": recorded["finished_at"]}
            base = tasks._state(directory)["active_base"]
            assert proof["expected"]
            archived_report = directory / "evidence" / two["id"] / "report.md"
            original = archived_report.read_bytes()
            if live_workspace_changed:
                (work / "unreviewed.txt").write_text("Written after the snapshot was prepared.", encoding="utf-8")
                (run / "report.md").write_text("A newer live report.", encoding="utf-8")
            else:
                archived_report.write_bytes(b"changed")
                with pytest.raises(ValueError, match="归档文件哈希不匹配"):
                    project_versions.prepare_version_record(directory, run, {}, base, **proof)
                archived_report.write_bytes(original)
                with pytest.raises(ValueError, match="无法核对"):
                    project_versions.prepare_version_record(directory, run, {}, base,
                                                             **{**proof, "finished_at": proof["finished_at"] + 1})
            archive_restart = ProjectTasks(manager, SessionStore(tasks.sessions.root))
            assert archive_restart.binding(project["id"])["accepted_run_id"] == two["id"]
            assert [version["number"] for version in archive_restart.versions(project["id"])] == [1, 2]
            recovered, record = archive_restart.accepted_version(project["id"], two["id"])
            assert record["accepted_sha256"] == recorded["accepted_sha256"]
            assert not (recovered / "unreviewed.txt").exists()
            assert archived_report.read_bytes() == original
        finally:
            if moved is not None:
                moved.rename(work)
    assert two["session_id"] == one["session_id"]
    assert two["base_run_id"] == one["id"]
    assert two["base_sha256"] == binding["accepted_sha256"]
    assert tasks.binding(project["id"])["accepted_run_id"] == two["id"]
    assert (Path(two["run_dir"]) / "workspace" / "reading.txt").read_text(encoding="utf-8") == "continued"
    assert (source / "reading.txt").read_text(encoding="utf-8") == "rejected"
    proof = json.loads((Path(two["run_dir"]) / "project-version.json").read_text(encoding="utf-8"))
    assert proof["base_run_id"] == one["id"]
    assert proof["base_sha256"] == binding["accepted_sha256"]
    assert proof["accepted_sha256"] == tasks.binding(project["id"])["accepted_sha256"]
    assert proof["number"] == 2
    assert proof["artifacts"][0]["path"] == "report.md"
    tasks._finish(project["id"], Path(two["run_dir"]))
    assert [row["number"] for row in tasks.versions(project["id"])] == [1, 2]
    versions = previews.inventory(project["id"])["versions"]
    assert [row["title"] for row in versions] == ["v2", "v1"]
    assert [item["path"] for item in versions[0]["artifacts"]] == ["report.md", "workspace/reading.txt"]
    candidate = previews.catalog.artifact_for_version(project["id"], two["id"], 1)
    assert candidate is not None and candidate.sha256 == proof["candidate_files"]["reading.txt"]
    assert candidate.path.read_bytes() == b"continued"

    profiles = store.root / "project-previews"
    profiles.mkdir()
    program = "import os; from http.server import HTTPServer,SimpleHTTPRequestHandler; " \
              "HTTPServer((os.environ['HOST'],int(os.environ['PORT'])),SimpleHTTPRequestHandler).serve_forever()"
    (profiles / f"{project['id']}.json").write_text(json.dumps({
        "launch": {"argv": [sys.executable, "-c", program], "health": "/"},
    }), encoding="utf-8")
    try:
        started = previews.change(project["id"], one["id"], "start")["versions"][1]
        assert started["canPreview"] is True
        deadline = time.monotonic() + 5
        while started["preview"]["status"] == "starting" and time.monotonic() < deadline:
            time.sleep(0.05)
            started = previews.inventory(project["id"])["versions"][1]
        assert started["preview"]["status"] == "ready"
        with urlopen(started["preview"]["url"] + "reading.txt", timeout=5) as response:
            assert response.read() == b"accepted"
    finally:
        previews.close()

    # Existing installations have only the latest accepted pointer and per-run evidence.
    state_path = tasks.root / project["id"] / "binding.json"
    old = json.loads(state_path.read_text(encoding="utf-8"))
    saved_versions = old.pop("versions")
    state_path.write_text(json.dumps(old), encoding="utf-8")
    first_project_proof = state_path.parent / "evidence" / one["id"] / "project-version.json"
    legacy = first_project_proof.rename(first_project_proof.with_suffix(".legacy"))
    try:
        migrated = ProjectTasks(manager, SessionStore(store.root)).versions(project["id"])
    finally:
        legacy.rename(first_project_proof)
    assert [(row["number"], row["run_id"]) for row in migrated] == [(1, one["id"]), (2, two["id"])]
    assert [(row["summary"], row["checks"], row["artifacts"]) for row in migrated] == [
        (row["summary"], row["checks"], row["artifacts"]) for row in saved_versions
    ]
    restored_report = previews.catalog.artifact_for_version(project["id"], one["id"], 0)
    assert restored_report is not None and restored_report.path.read_bytes() == original_report

    # Reports are archived separately and should remain available after source retirement.
    latest_source = state_path.parent / "versions" / two["id"]
    retired_source = latest_source.rename(latest_source.with_name("retired-source"))
    try:
        state_path.write_text(json.dumps(old), encoding="utf-8")
        archived_tasks = ProjectTasks(manager, SessionStore(store.root))
        archived_previews = ProjectPreviews(archived_tasks.sessions, archived_tasks)
        recovered = archived_previews.inventory(project["id"])["versions"]
        assert [(item["title"], item["canPreview"]) for item in recovered] == [("v2", False), ("v1", True)]
        assert archived_tasks.accepted_version(project["id"], one["id"])[1] == first_version
        with pytest.raises(ValueError, match="快照不可读取"):
            archived_tasks.accepted_version(project["id"], two["id"])
        report = archived_previews.catalog.artifact_for_version(project["id"], two["id"], 0)
        assert report is not None and report.path.read_bytes() == original
        assert archived_previews.catalog.artifact_for_version(project["id"], two["id"], 1) is None
    finally:
        retired_source.rename(latest_source)

    with pytest.raises(ValueError, match="重新确认任务的起点"):
        tasks.submit(project["id"], "The card showed an empty starting point", expected_empty_base=True)
    with pytest.raises(LookupError, match="找不到此项目已验收的版本"):
        tasks.submit(project["id"], "Cannot fork a failed run", base_run_id=failed["id"])
    orphan_brief = tasks.sessions.add_brief(two["session_id"], "Unrelated draft", "Never link this to another task")
    three = tasks.submit(project["id"], "Rework from the chosen v1", title="Pinned task", base_run_id=one["id"])
    assert three["base_run_id"] == one["id"] and three["base_sha256"] == first_version["accepted_sha256"]
    assert _wait(manager, three)["status"] == "done"
    frozen, third_version = tasks.accepted_version(project["id"], three["id"])
    assert third_version["number"] == 3 and third_version["base_run_id"] == one["id"]
    assert (frozen / "reading.txt").read_text(encoding="utf-8") == "reworked from v1"
    untouched, _ = tasks.accepted_version(project["id"], two["id"])
    assert (untouched / "reading.txt").read_text(encoding="utf-8") == "continued"
    briefs = tasks.sessions.get(three["session_id"])["briefs"]
    assert any(item["title"] == "Pinned task" and item["run_id"] == three["id"] for item in briefs)
    assert next(item for item in briefs if item["id"] == orphan_brief["id"])["run_id"] is None
    forked = json.loads(state_path.read_text(encoding="utf-8"))
    original_history = forked.pop("versions")
    archive = state_path.parent / "evidence"
    head_proof = archive / three["id"] / "project-version.json"
    modern = json.loads(head_proof.read_text(encoding="utf-8"))
    assert modern["previous_accepted"] == {"run_id": two["id"], "sha256": original_history[1]["accepted_sha256"]}
    legacy_head = {key: value for key, value in modern.items() if key != "previous_accepted"}
    head_proof.write_text(json.dumps(legacy_head), encoding="utf-8")
    state_path.write_text(json.dumps(forked), encoding="utf-8")
    assert tasks.versions(project["id"]) == original_history
    head_proof.write_text(json.dumps(modern), encoding="utf-8")

    # Another v2 reached the proof-writing step but never became the project head.
    uncommitted = "project-maintenance-0000000000000000"
    shutil.copytree(untouched, state_path.parent / "versions" / uncommitted)
    shutil.copytree(archive / two["id"], archive / uncommitted)
    stray_proof = archive / uncommitted / "project-version.json"
    stray = json.loads(stray_proof.read_text(encoding="utf-8"))
    stray["run_id"] = uncommitted
    stray_proof.write_text(json.dumps(stray), encoding="utf-8")
    state_path.write_text(json.dumps(forked), encoding="utf-8")
    restored = ProjectTasks(manager, SessionStore(store.root)).versions(project["id"])
    assert [(row["number"], row["run_id"]) for row in restored] == [(1, one["id"]), (2, two["id"]), (3, three["id"])]
    assert restored == original_history

    # The run may be pruned independently of the project snapshot and its evidence.
    pruned_proof = Path(two["run_dir"]) / "project-version.json"
    pruned_proof.rename(pruned_proof.with_suffix(".retired"))
    state_path.write_text(json.dumps(forked), encoding="utf-8")
    assert tasks.versions(project["id"]) == original_history

    # Losing the remaining project proof as well leaves a gap without renumbering.
    project_proof = tasks.root / project["id"] / "evidence" / two["id"] / "project-version.json"
    project_proof.rename(project_proof.with_suffix(".retired"))
    state_path.write_text(json.dumps(forked), encoding="utf-8")
    assert [row["number"] for row in tasks.versions(project["id"])] == [1, 3]
    four = tasks.submit(project["id"], "Continue from the selected version after older archive loss",
                        base_run_id=three["id"])
    assert four["base_run_id"] == three["id"]
    assert _wait(manager, four)["status"] == "done"
    assert [row["number"] for row in tasks.versions(project["id"])] == [1, 3, 4]

    snapshot = frozen / "reading.txt"
    snapshot.write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="哈希不匹配"):
        tasks.accepted_version(project["id"], three["id"])
    with pytest.raises(ValueError, match="哈希不匹配"):
        tasks.submit(project["id"], "Do not start from tampered snapshot", base_run_id=three["id"])


def test_failed_session_run_link_does_not_survive_in_memory(tmp_path, monkeypatch):
    sessions = SessionStore(tmp_path / "sessions")
    project = sessions.create_project("项目")
    session = sessions.create("维护", project["id"], project["name"])
    before = sessions.get(session["id"])

    def write_failed():
        raise OSError("simulated unavailable session store")

    with monkeypatch.context() as fault:
        fault.setattr(sessions, "_save", write_failed)
        with pytest.raises(OSError, match="unavailable session store"):
            sessions.attach_run(session["id"], "prepared-run", brief=("标题", "要求"))
        assert sessions.get(session["id"]) == before
    sessions.attach_run(session["id"], "prepared-run", brief=("标题", "要求"))
    durable = SessionStore(sessions.root).get(session["id"])
    assert durable["run_ids"] == ["prepared-run"]
    assert [brief["run_id"] for brief in durable["briefs"]] == ["prepared-run"]

