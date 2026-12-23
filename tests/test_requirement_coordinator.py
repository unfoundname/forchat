"""Boundary between delivery orchestration and implementation, via actual runtime tools."""
import json
import shutil
from threading import Event

import pytest
from test_requirement_driven import (
    FLOW,
    WORKFLOWS,
    _case,
    _collect,
    _dispatch,
    _report,
    _responder,
    _scope,
    _write_and_commit,
)
from test_requirement_plan import _specs, _workflow

from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef, WorkflowError
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.delivery.delivery_commands import delivery_plan
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")


def _legacy_delivery():
    """Frozen pre-5.6 flows could produce local archives in a child worktree."""
    raw = _workflow().to_dict()
    raw["workers"]["root"]["command_after_dispatch"] = True
    return WorkflowDef.from_dict(raw, WORKFLOWS / FLOW, known_tools=set(build()))


def _run(tmp_path, scripts, *, before_turn=None, seed=None, workflow=None, project_name="project"):
    project = tmp_path / project_name
    project.mkdir()
    for path, body in (seed or {}).items():
        (project/path).write_text(body, encoding="utf8")
    initialize_snapshot_repository(project, empty=not seed)
    next_call = _responder(scripts)

    def respond(messages):
        if before_turn:
            before_turn(messages[0]["content"])
        return next_call(messages)

    runtime = Runtime(workflow or _workflow(), FakeProvider(respond), tmp_path / "events",
                      workspace=RunWorkspace.at(project), external_tools=build(),
                      worktree_factory=GitWorktreeFactory(project, project / ".worktrees" / "test"))
    root = runtime.start("Publish the result.")
    assert not any(scripts.values()), scripts
    return runtime, root


def test_dispatch_does_not_grant_the_coordinator_an_interactive_shell(tmp_path):
    stop = ("report", {"verdict": "FAIL", "summary": "No implementation yet."})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("output")], "wait": True})],
            [("bash", {"command": ["python", "-c", "print('inline')"]})],
            [stop],
        ],
        "n002-work": [[("report", {**stop[1], "delivery_commands": [["python", "not_ready.py"]]})]],
    })
    try:
        specs = _specs(runtime, root)
        assert "merge" in specs["wait"]["properties"]
        assert specs["bash"]["properties"]["command"]["type"] == "array"
        assert not delivery_plan(runtime, root).commands
        assert "bash" in _specs(runtime, runtime.workers["n002-work"])
        assert runtime.workers["n002-work"].report.verdict == "FAIL"
        assert not runtime.workers["n002-work"].report.delivery_commands
        failed = runtime.workers["n002-work"].report.slice_revision
        wait = runtime._tool_wait_workers(root, runtime.wf.workers["root"],
                                          {"worker_ids": ["n002-work"], "include_receipts": True})
        assert failed["head"] in wait and "after_delivery=1" in wait and "FAIL" in wait
        rejected, = runtime.log.query(type="tool_rejected", worker_id=root.id)
        assert rejected["reason"] == "delivery_command"
    finally:
        runtime.log.close()


def test_empty_dispatch_folder_is_a_valid_search_root_before_first_spawn(tmp_path):
    runtime, _ = _run(tmp_path, {
        "n001-root": [
            [("glob", {"pattern": "**/*", "path": str(tmp_path / "project/.worktrees/test")})],
            [("glob", {"pattern": "**/*", "path": ".worktrees/unrelated"})],
            [("report", {"verdict": "FAIL", "summary": "End of probe."})],
        ],
    })
    try:
        current, unknown = (row["result"] for row in runtime.log.iter_events("tools")
                            if row.get("tool") == "glob" and row["type"] == "tool_result")
        assert "0 个" in current and "错误" not in current
        assert "搜索起点目录不存在" in unknown
    finally:
        runtime.log.close()


def test_only_merged_delivery_commands_run_and_signoff_requires_review(tmp_path):
    package = ["python", "release.py", "result.txt"]
    result = _report("output")
    handoff = ("report", {**result[1], "delivery_commands": [package]})
    scope = _scope("output", "result.txt", "release.py")
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("output")], "wait": True})],
            [("bash", {"command": package})],
            [_collect("n002-work")],
            [("run_checks", {"check_scope": scope})],
            [("bash", {"command": ["python", "other.py"]}),
             ("bash", {"command": ["python", "release.py", "other.py"]}),
             ("bash", {"command": package, "cwd": "elsewhere"}),
             ("bash", {"command": "python release.py"}),
             ("bash", {"command": package})],
            [("run_checks", {"check_scope": scope})],
            [result],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Inspect the result."}], "wait": True})],
            [result],
        ],
        "n002-work": [
            _write_and_commit("output", {
                "result.txt": "done",
                "test_output.py": "from pathlib import Path\nassert Path('result.txt').read_text() == 'done'\n",
                "release.py": "from pathlib import Path\nimport sys\nPath('bundle').write_bytes(Path(sys.argv[1]).read_bytes())\n",
                "other.py": "from pathlib import Path\nPath('unexpected').touch()\n",
            }),
            [("run_checks", {"check_scope": scope})],
            [handoff],
        ],
        "n003-reviewer": [[("run_checks", {})], [result]],
    })
    try:
        assert root.report.verdict == "PASS"
        assert (runtime.workspace.root / "bundle").read_text() == "done"
        assert not (runtime.workspace.root / "unexpected").exists()
        rejected = runtime.log.query(type="tool_rejected", worker_id=root.id)
        assert [r["reason"] for r in rejected] == ["delivery_command", "pending_delivery_commands"] + ["delivery_command"] * 4
        assert len(runtime.log.query(type="integration_checks_assigned", worker_id=root.id)) == 1
        assert len(runtime.log.query(type="checks_result", worker_id=root.id)) == 1
        entry, = [e["delivery_command"] for e in runtime.log.query(type="tool_result", worker_id=root.id)
                  if "delivery_command" in e]
        assert entry["argv"] == package and entry["exit_code"] == 0
        assert entry["commit"] == runtime.log.query(type="slice_merged")[0]["target"]
        assert len(runtime.log.query(type="report_rejected", worker_id=root.id)) == 1
        assert "enum" not in _specs(runtime, root)["bash"]["properties"]["command"]
        assert [list(c.argv) for c in delivery_plan(runtime, root).commands] == [package]
        assert any(json.dumps(package) in row["result"] for row in runtime.log.iter_events("tools")
                   if row["type"] == "tool_result" and row["tool"] == "wait_workers")
        implementation_report = _specs(runtime, runtime.workers["n002-work"])["report"]["properties"]
        assert "delivery_commands" in implementation_report and "review_commit" not in implementation_report
        assert "source_commit" in implementation_report
        assert "delivery_commands" not in _specs(runtime, root)["report"]["properties"]
        assert "bash" in _specs(runtime, runtime.workers["n003-reviewer"])
    finally:
        runtime.log.close()


def test_coordination_is_opt_in_and_does_not_duplicate_shell_entry_points():
    raw = _workflow().to_dict()
    assert raw["workers"]["root"]["coordination_only"] is True
    template = raw["workers"]["root"]
    template["tools"].append("git")
    with pytest.raises(WorkflowError, match="coordination_only"):
        WorkflowDef.from_dict(raw, WORKFLOWS / FLOW, known_tools=set(build()))
    template["tools"].pop()
    del template["defer_acceptance"]
    del template["coordination_only"]
    raw["version"] = 2
    legacy = WorkflowDef.from_dict(raw, WORKFLOWS / FLOW, known_tools=set(build()))
    assert not legacy.workers["root"].coordination_only
    assert "coordination_only" not in legacy.to_dict()["workers"]["root"]


def test_conflicting_outputs_for_same_command_return_to_owners_without_crashing(tmp_path):
    scripts = {"n001-root": [
        [("spawn_batch", {"children": [_dispatch("first"), _dispatch("second")],
                          "acceptance_cases": [_case("first"), _case("second")]})],
        [_collect("n002-work", "n003-work")],
        [("report", {"verdict": "FAIL", "summary": "Conflicting declarations."})],
    ]}
    for owner, name in (("n002-work", "first"), ("n003-work", "second")):
        scripts[owner] = [
            _write_and_commit(name, {"package.py": "print('package')", f"test_{name}.py": "assert 1\n",
                                      f"{name}.txt": name}),
            [("run_checks", {"check_scope": _scope(name, f"{name}.txt")})],
            [("report", {**_report(name)[1], "delivery_commands": [
                {"command": ["python", "package.py"], "outputs": [name + ".zip"]}]})],
        ]
    runtime, root = _run(tmp_path, scripts)
    try:
        assert not runtime.log.query(type="worker_error")
        assert root.report.verdict == "FAIL"
        result, = [e["result"] for e in runtime.log.query(type="tool_result", worker_id=root.id)
                   if e["tool"] == "wait_workers"]
        assert "冲突" in result and "n002-work" in result and "n003-work" in result
        assert " send " in result and "send_worker" not in result
        assert {"bash", "send"} <= _specs(runtime, root).keys()
        assert not delivery_plan(runtime, root).commands
    finally:
        runtime.log.close()


def test_failed_rebuild_supersedes_a_previous_success_and_survives_replay(tmp_path):
    package = ["python", "package.py"]
    command = ("bash", {"command": package, "timeout_seconds": 20})
    acceptance = _scope("export", "result.txt", "package.py")
    report = _report("export")[1]
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("export")]})],
            [_collect("n002-work")],
            [command], [("run_checks", {"check_scope": acceptance})],
            [command],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Review it."}], "wait": True})],
            [("report", {"verdict": "FAIL", "summary": "Build failed."})],
        ],
        "n002-work": [
            _write_and_commit("export", {
                "result.txt": "data",
                "test_export.py": "from pathlib import Path\nassert Path('result.txt').read_text() == 'data'\n",
                "package.py": ("from pathlib import Path\nf = Path('bundle')\n"
                               "if f.exists(): raise SystemExit(23)\nf.write_bytes(Path('result.txt').read_bytes())\n"),
            }),
            [("run_checks", {"check_scope": acceptance})],
            [("report", {**report, "delivery_commands": [["python", "-c", "print(1)"]]})],
            [("report", {**report, "delivery_commands": [package]})],
        ],
    })
    try:
        invalid, = runtime.log.query(type="report_pending", worker_id="n002-work")
        assert "delivery_commands" in invalid["missing"]
        assert not runtime.log.query(type="report_rejected", worker_id="n002-work")
        entries = [e["delivery_command"] for e in runtime.log.query(type="tool_result", worker_id=root.id)
                   if "delivery_command" in e]
        assert [entry["exit_code"] for entry in entries] == [0, 23]
        assert len(runtime.workers) == 2
        refusal, = runtime.log.query(type="spawn_rejected", worker_id=root.id)
        assert refusal["reason"] == "pending_delivery_commands"
    finally:
        runtime.log.close()
    restored = Runtime(_workflow(), FakeProvider([]), runtime.dir, workspace=runtime.workspace, external_tools=build(),
                       worktree_factory=runtime.worktree_factory, restore=True)
    try:
        tools = _specs(restored, restored.workers[root.id])
        assert "bash" in tools and "run_checks" in tools
        assert delivery_plan(restored, restored.workers[root.id]).pending
    finally:
        restored.log.close()


def test_verified_package_survives_repair_and_new_commit_requires_a_fresh_build(tmp_path):
    package = ["python", "package.py"]
    command = ("bash", {"command": package})
    scope = _scope("export", "result.txt", "package.py")
    check = ("run_checks", {"check_scope": scope})
    report = _report("export")
    offer = ("report", {**report[1], "delivery_commands": [{"command": package, "outputs": ["bundle.zip"]}]})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("export")]})],
            [_collect("n002-work")], [command], [check],
            [("send_worker", {"worker_id": "n002-work", "after_delivery": 1,
                              "message": "Change result.txt to final and verify the updated export."})],
            [_collect("n002-work")], [("run_checks", {})], [command], [("run_checks", {})],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Review bundle."}], "wait": True})],
            [report],
        ],
        "n002-work": [
            _write_and_commit("export", {
                "result.txt": "draft",
                "test_export.py": ("from pathlib import Path\n"
                                   "assert Path('result.txt').read_text() in {'draft','final'}\n"
                                   "if Path('bundle.zip').exists():\n"
                                   "    assert Path('bundle.zip').read_bytes()==Path('result.txt').read_bytes()\n"),
                "package.py": "from pathlib import Path\nPath('bundle.zip').write_bytes(Path('result.txt').read_bytes())\n",
            }),
            [check], [offer],
            _write_and_commit("repair", {"result.txt": "final"}), [("run_checks", {})], [offer],
        ],
        "n003-reviewer": [[("run_checks", {})], [report]],
    })
    try:
        assert root.report.verdict == "PASS"
        assert (runtime.workspace.root / "bundle.zip").read_text() == "final"
        merges = runtime.log.query(type="slice_merged", worker_id=root.id)
        assert [event["owner_delivery"] for event in merges] == [1, 2]
        builds = [event["delivery_command"] for event in runtime.log.query(type="tool_result", worker_id=root.id)
                  if "delivery_command" in event]
        assert [entry["commit"] for entry in builds] == [event["target"] for event in merges]
        assert builds[0]["outputs"]["bundle.zip"] != builds[1]["outputs"]["bundle.zip"]
        for owner in (root, runtime.workers["n003-reviewer"]):
            assert owner.report.check_receipt["candidate_files"]["bundle.zip"] == builds[1]["outputs"]["bundle.zip"]
        refusal, = runtime.log.query(type="tool_rejected", worker_id=root.id)
        assert refusal["reason"] == "pending_delivery_commands"
    finally:
        runtime.log.close()


@pytest.mark.parametrize("data", ["first", "different"])
def test_tracked_archive_rebuild_preserves_only_timestamp_identical_candidates(tmp_path, data):
    from hashlib import sha256
    from zipfile import ZipFile

    check = ("run_checks", {"check_scope": _scope("export", "bundle.zip", "package.py")})
    command = ["python", "package.py", "2026", data]
    report = ("report", {**_report("export")[1], "delivery_commands": [command]})
    stop = ("report", {"verdict": "FAIL", "summary": "Probe finished."})
    runtime, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("export")]})],
            [_collect("n002-work")], [("bash", {"command": command})], [check], [stop],
        ],
        "n002-work": [
            _write_and_commit("package", {
                "package.py": ("import sys,zipfile\n"
                               "with zipfile.ZipFile('bundle.zip','w') as z:\n"
                               "    item=zipfile.ZipInfo('item.txt',(int(sys.argv[1]),1,1,0,0,0))\n"
                               "    z.writestr(item,sys.argv[2])\n"),
                "test_export.py": "from zipfile import ZipFile\nassert ZipFile('bundle.zip').read('item.txt')==b'first'\n",
            }),
            [("bash", {"command": ["python", "package.py", "2020", "first"]}),
             ("bash", {"command": ["git", "add", "--", "bundle.zip"]}),
             ("bash", {"command": ["git", "commit", "-m", "archive"]})],
            [check], [report],
        ],
    }, workflow=_legacy_delivery())
    try:
        receipts = [e["delivery_command"] for e in runtime.log.query(type="tool_result", worker_id=root.id)
                    if "delivery_command" in e]
        assert len(receipts) == 1
        path = runtime.workspace.root / "bundle.zip"
        with ZipFile(path) as z:
            assert z.read("item.txt").decode() == data
            assert z.infolist()[0].date_time[0] == (2020 if data == "first" else 2026)
        if data == "first":
            record = receipts[0]["rebuilt"]["bundle.zip"]
            saved = runtime.dir / record["artifact"]
            assert sha256(saved.read_bytes()).hexdigest() == record["sha256"]
            assert ZipFile(saved).infolist()[0].date_time[0] == 2026
            assert runtime.log.query(type="checks_result", worker_id=root.id)[0]["passed"]
        else:
            assert not receipts[0].get("rebuilt")
            assert not runtime.log.query(type="checks_result", worker_id=root.id)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("version", [3, 5])
def test_planning_tools_offer_directory_lookup_and_only_relevant_dispatch_inputs(tmp_path, version):
    flow = _workflow()
    if version == 3:
        raw = flow.to_dict()
        raw["version"] = 3
        raw["workers"] = {key: raw["workers"][key] for key in ("root", "work", "reviewer")}
        raw["workers"]["root"]["can_spawn"] = ["work", "reviewer"]
        raw["workers"]["work"]["can_spawn"] = ["work"]
        del raw["workers"]["root"]["defer_acceptance"]
        raw["workers"]["root"]["command_after_dispatch"] = True
        flow = WorkflowDef.from_dict(raw, WORKFLOWS / FLOW, known_tools=set(build()))
    runtime = Runtime(flow, FakeProvider([]), tmp_path / "run", external_tools=build(),
                      workspace=RunWorkspace.at(tmp_path))
    try:
        root = runtime._create_worker("root", "Import and export.", None, 0)
        child = runtime._create_worker("work", "Deliver export.", root, 1)
        tools = _specs(runtime, root)
        assert {"glob", "bash", "run_checks"} <= tools.keys()
        assert "enum" not in tools["bash"]["properties"]["command"]
        assert "glob" not in _specs(runtime, child)
        for worker in (root, child):
            item = _specs(runtime, worker)["dispatch"]["properties"]["children"]["items"]
            fields = item["properties"]
            if version == 3:
                assert {"template", "task", "dedupe_key", "acceptance_cases", "required_inputs"} <= fields.keys()
                assert fields["template"]["enum"] == (["work", "reviewer"] if worker is root else ["work"])
            else:
                assert item["required"] == ["task"]
                assert set(fields) == {"task", "acceptance_cases", "recheck_of", "template","dedupe_key","after","write_scopes"}
                assert "pool" in _specs(runtime,worker)["dispatch"]["properties"]
                assert fields["template"]["enum"] == flow.workers[worker.template].can_spawn
            assert not ({"required_checks", "check_scope", "paths", "required_check_receipt",
                         "report_required_outputs"} & fields.keys())
    finally:
        runtime.log.close()


def test_truncated_coordinator_round_does_not_suggest_writing_product_code(tmp_path):
    prompts = []

    def respond(messages):
        prompts.append(messages[-1]["content"])
        if len(prompts) == 1:
            return [{"choices": [{"delta": {}, "finish_reason": "length"}]}]
        return tool_chunks([("report", {"verdict": "FAIL", "summary": "Recovery exercised."})])

    runtime = Runtime(_workflow(), FakeProvider(respond), tmp_path / "log", external_tools=build(),
                      workspace=RunWorkspace.at(tmp_path))
    try:
        runtime.start("Deliver two independent tools.")
        assert len(prompts) == 2
        assert "dispatch" in prompts[1] and "spawn_batch" not in prompts[1] and "write" not in prompts[1]
    finally:
        runtime.log.close()


def test_lone_partial_assignment_prompts_once_without_forcing_extra_workers(tmp_path):
    release = Event()
    stop = ("report", {"verdict": "FAIL", "summary": "Probe ends here."})
    wait = ("wait_workers", {"worker_ids": ["n002-work"], "timeout_seconds": 0.15})
    scripts = {
        "n001-root": [
            [("write_contract", {"key": "records", "content": "An array, e.g. [3,4]", "status": "frozen"})],
            [("spawn_batch", {"acceptance_cases": [_case("input"), _case("display"), _case("export")],
                              "children": [_dispatch("input")]})],
            [wait], [wait], [stop],
        ],
        "n002-work": [[stop]],
    }

    def hold_implementation(system):
        if "你的 worker id 是 n002-work" in system:
            release.wait(10)
        if "你的 worker id 是 n001-root" in system and len(scripts["n001-root"]) == 1:
            release.set()

    runtime, root = _run(tmp_path, scripts, before_turn=hold_implementation)
    try:
        waits = [e["result"] for e in EventLog.iter_existing(runtime.dir, "tools")
                 if e["type"] == "tool_result" and e["tool"] == "wait_workers"]
        assert len(waits) == 2
        assert all(part in waits[0] for part in ("display", "export", "records", "spawn_batch"))
        assert "spawn_batch" not in waits[1]
        assert len(runtime.workers) == 2
        reminders = runtime.log.query(type="fanout_nudge", worker_id=root.id)
        assert [r["reason"] for r in reminders] == ["contract_ready", "partial_assignment"]
    finally:
        runtime.log.close()


def test_frozen_interface_wakes_coordinator_before_owner_finishes(tmp_path):
    release = Event()
    stop = ("report", {"verdict": "FAIL", "summary": "End dependency probe."})
    scripts = {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("source")]})],
            [("wait_workers", {"worker_ids": ["n002-work"], "timeout_seconds": 6})],
            [("spawn_batch", {"children": [_dispatch("view")]})],
            [("wait_workers", {"worker_ids": ["n002-work", "n003-work"], "until": "all"})],
            [stop],
        ],
        "n002-work": [
            [("write_contract", {"key": "api", "content": "Record list", "status": "draft"}),
             ("write_contract", {"key": "api", "content": "Record list [1,2]", "status": "frozen", "replace": True})],
            [stop],
        ],
        "n003-work": [[stop]],
    }

    def hold_implementation(system):
        if "你的 worker id 是 n002-work" in system and len(scripts["n002-work"]) == 1:
            release.wait(12)
        if "你的 worker id 是 n003-work" in system:
            release.set()

    runtime, root = _run(tmp_path, scripts, before_turn=hold_implementation)
    try:
        message, = runtime.log.query(type="worker_message_queued", worker_id=root.id)
        assert message["sender"] == "n002-work" and "api" in message["text"] and "v2" in message["text"]
        waits = [e["result"] for e in EventLog.iter_existing(runtime.dir, "tools")
                 if e["type"] == "tool_result" and e["tool"] == "wait_workers"]
        assert "提前结束等待" in waits[0] and release.is_set()
    finally:
        runtime.log.close()
