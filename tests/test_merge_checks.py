"""Early, committed product checks can report issues without issuing final acceptance."""

import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _scope, _write_and_commit

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="Git required")
STOP = ("report", {"verdict": "FAIL", "summary": "Probe complete"})
REVIEW = ("dispatch", {"children": [{"template": "reviewer", "task": "Verify current result"}], "wait": True})


def check(name, files, *, inputs=None):
    scope = _scope(name, *files)
    if inputs is not None:
        scope["checks"][0]["on_merge"] = inputs
    return "run_checks", {"check_scope": scope}


def start(*names):
    return "dispatch", {"children": [{"task": "Implement " + n, "acceptance_cases": [n]} for n in names]}


def wait(wid):
    return "wait", {"worker_ids": [wid], "until": "all"}


def test_early_observation_never_counts_as_integrated_or_independent_evidence(tmp_path, monkeypatch):
    common = check("view", ["view.txt"])
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [
                [start("view")],
                [wait("n002-work")],
                [REVIEW],
                [wait("n002-work")],
                [common],
                [REVIEW],
                [_report("view")],
            ],
            "n002-work": [
                _write_and_commit(
                    "view",
                    {
                        "view.txt": "hello",
                        "test_view.py": "from pathlib import Path\nassert Path('view.txt').read_text()=='hello'\n",
                    },
                ),
                [check("view", ["view.txt"], inputs=[])],
                [_report("view")],
            ],
            "n003-reviewer": [[("run_checks", {})], [_report("view")]],
        },
    )
    try:
        assert root.report.verdict == "PASS"
        (early,) = rt.log.query(type="merge_check_result")
        assert early["owner"] == "n002-work" and early["status"] == "passed"
        assert rt.log.query(type="spawn_rejected", worker_id=root.id)
        (normal,) = rt.log.query(type="checks_result", worker_id=root.id)
        (second,) = rt.log.query(type="checks_result", worker_id="n003-reviewer")
        assert early["ts"] < normal["ts"] < second["ts"]
        assert not rt.log.query(type="worker_followup_requested")

        # A repeated observation reads offers, statuses and waiting reasons together.
        from forchat.workflows import merge_checks
        from forchat.workflows.delivery.delivery_commands import delivery_plan

        plan = delivery_plan(rt, root)
        events = rt.log.iter_events
        scans = []

        def count(stream="events"):
            scans.append(stream)
            yield from events(stream)

        monkeypatch.setattr(merge_checks, "delivery_plan", lambda *_: plan)
        monkeypatch.setattr(rt.log, "iter_events", count)
        assert not merge_checks.check_ready(rt, root, [])
        assert scans == ["events"]
    finally:
        rt.log.close()


def test_counterpart_late_wakes_the_original_owner_once_before_packaging(tmp_path):
    probe = """from pathlib import Path
counterpart=Path('service.txt')
if counterpart.exists():
    assert counterpart.read_text()==Path('view.txt').read_text(), 'view does not match service'
"""
    local = check("view", ["view.txt"], inputs=["service.txt"])
    check_both = (
        "run_checks",
        {
            "check_scope": {
                "checks": [
                    {"name": "view", "script": "test_view.py"},
                    {"name": "service", "script": "test_service.py"},
                ],
                "candidate_files": ["view.txt", "service.txt"],
            }
        },
    )
    final = _report("service")
    final[1]["case_results"].update(_report("view")[1]["case_results"])
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [
                [start("view", "service")],
                [wait("n002-work")],
                [wait("n003-work")],
                [wait("n002-work")],
                [wait("n002-work")],
                [check_both],
                [REVIEW],
                [final],
            ],
            "n002-work": [
                _write_and_commit("local view", {"view.txt": "stub", "test_view.py": probe}),
                [local],
                [_report("view")],
                _write_and_commit("match contract", {"view.txt": "ready"}),
                [("run_checks", {})],
                [_report("view")],
            ],
            "n003-work": [
                _write_and_commit("service", {"service.txt": "ready", "test_service.py": "assert True"}),
                [check("service", ["service.txt"])],
                [_report("service")],
            ],
            "n004-reviewer": [[("run_checks", {})], [final]],
        },
    )
    try:
        assert root.report.verdict == "PASS"
        events = rt.log.query(type="merge_check_result")
        assert [e["status"] for e in events] == ["check_failed", "passed"]
        assert len({e["fingerprint"] for e in events}) == 2
        (follow,) = rt.log.query(type="worker_followup_requested")
        assert follow["worker_id"] == "n002-work" and follow["delivery"] == 2
        assert follow["scope"]["names"] == ["view"] and "test_view.py" in follow["message"]
        assert follow["ts"] < rt.log.query(type="checks_result", worker_id=root.id)[0]["ts"]
        assert (rt.workspace.root / "view.txt").read_text() == "ready"
        assert rt.workers["n004-reviewer"].report.verdict == "PASS"
    finally:
        rt.log.close()


def test_wait_all_does_not_delay_a_ready_check_until_an_unrelated_worker_finishes(tmp_path):
    import time

    marker = tmp_path / "project" / ".screenshots" / "n001-root"
    waited = []

    def before(system):
        if "n003-work" in system and not waited:
            waited.append(True)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not list(marker.rglob("ready.txt")):
                time.sleep(0.05)

    script = """import os
from pathlib import Path
if Path('.git').is_dir():
    Path(os.environ['FORCHAT_EVIDENCE_DIR'],'ready.txt').write_text('verified')
"""
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[start("ready", "other")], [("wait", {"until": "all"})], [STOP]],
            "n002-work": [
                _write_and_commit("ready", {"test_ready.py": script}),
                [check("ready", ["test_ready.py"], inputs=[])],
                [_report("ready")],
            ],
            "n003-work": [
                _write_and_commit("other", {"test_other.py": "assert True"}),
                [check("other", ["test_other.py"])],
                [_report("other")],
            ],
        },
        before_turn=before,
    )
    try:
        (result,) = rt.log.query(type="merge_check_result")
        (other,) = rt.log.query(type="worker_done", worker_id="n003-work")
        assert result["status"] == "passed" and result["ts"] < other["ts"]
        assert root.report.verdict == "FAIL" and root.check_receipt is None
    finally:
        rt.log.close()


def test_declared_build_output_can_wake_a_waiting_probe_but_untracked_guess_cannot(tmp_path):
    probe = """from pathlib import Path
target=Path('dist/out.txt')
if target.exists(): assert target.read_text()=='ready'
"""
    command = ["python", "build.py"]
    report = _report("package")
    report[1]["delivery_commands"] = [{"command": command, "outputs": ["dist/out.txt"]}]
    run = ("bash", {"command": command})
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[start("package")], [wait("n002-work")], [run], [run], [STOP]],
            "n002-work": [
                _write_and_commit(
                    "entry",
                    {
                        "build.py": "from pathlib import Path\nPath('dist').mkdir(exist_ok=True)\nPath('dist/out.txt').write_text('ready')",
                        "test_package.py": probe,
                        ".gitignore": "dist/\n",
                    },
                ),
                [check("package", ["build.py"], inputs=["dist/out.txt"])],
                [report],
            ],
        },
    )
    try:
        (first,) = rt.log.query(type="merge_check_result")
        (signed,) = [
            r for r in rt.log.query(type="tool_result", worker_id=root.id) if r.get("delivery_command")
        ]
        assert signed["ts"] < first["ts"] and first["status"] == "passed"
        assert rt.log.query(type="command_outputs_reused")
        assert root.check_receipt is None
    finally:
        rt.log.close()


def test_nested_probe_reaches_the_root_only_with_its_integrated_source(tmp_path):
    from test_requirement_plan import _specs

    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[start("page")], [wait("n002-work")], [STOP]],
            "n002-work": [
                [start("view")],
                [wait("n003-work")],
                _write_and_commit("parent", {"test_page.py": "assert True"}),
                [check("page", ["view.txt"])],
                [_report("page")],
            ],
            "n003-work": [
                _write_and_commit(
                    "view",
                    {
                        "view.txt": "ready",
                        "test_view.py": "from pathlib import Path\nassert Path('view.txt').read_text()=='ready'",
                    },
                ),
                [check("view", ["view.txt"], inputs=[])],
                [_report("view")],
            ],
        },
    )
    try:
        assert rt.workers["n002-work"].report.verdict == "PASS"
        (item,) = rt.log.query(type="merge_check_result")
        assert item["worker_id"] == root.id and item["owner"] == "n003-work" and item["status"] == "passed"
        merged = rt.log.query(type="slice_merged", worker_id=root.id)
        assert item["commit"] == merged[-1]["target"]
        assert (
            "on_merge"
            in _specs(rt, rt.workers["n003-work"])["run_checks"]["properties"]["checks"]["items"]["properties"]
        )
    finally:
        rt.log.close()


@pytest.mark.parametrize(
    "names, covers, expected",
    [
        (["service"], None, ["service"]),
        (["service", "sync"], ["sync"], ["sync"]),
        (["service", "sync"], None, []),
        (["service", "sync"], ["missing"], None),
    ],
)
def test_local_labels_do_not_drop_or_misroute_prechecks(tmp_path, names, covers, expected):
    from test_requirement_plan import _specs

    local = check("probe", ["test_probe.py"], inputs=[])
    if covers:
        local[1]["check_scope"]["checks"][0]["covers"] = covers
    report = _report(names[0])
    for name in names[1:]:
        report[1]["case_results"].update(_report(name)[1]["case_results"])
    dispatch = ("dispatch", {"children": [{"task": "Write service", "acceptance_cases": names}]})
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[dispatch], [wait("n002-work")], [wait("n002-work")], [STOP]],
            "n002-work": [
                _write_and_commit("entry", {"test_probe.py": "assert True"}),
                [local],
                [report],
            ],
        },
    )
    try:
        child = rt.workers["n002-work"]
        assert child.report.verdict == "PASS"
        results = rt.log.query(type="merge_check_result")
        if expected is None:
            assert not results
            assert "missing" in str(rt.log.query(type="slice_merged")[0]["merge_check_notices"])
        else:
            (event,) = results
            assert event["status"] == "passed" and event["targets"] == expected
        spec = _specs(rt, child)["run_checks"]["properties"]["checks"]["items"]["properties"]
        assert "covers" in spec and "on_merge" in spec
        assert not rt.log.query(type="worker_followup_requested")
        assert root.check_receipt is None
    finally:
        rt.log.close()


def test_latest_delivery_replaces_earlier_offers():
    from types import SimpleNamespace

    from forchat.workflows.merge_checks import _offers

    child = SimpleNamespace(id="child", parent_id="root", delivery=2)
    event = {"owner": "child", "owner_delivery": 1, "merge_checks": [{"checks": [{"script": "old.py"}]}]}
    rt = SimpleNamespace(workers={"child": child}, log=SimpleNamespace(query=lambda **kw: [event]))
    assert not list(_offers(rt, SimpleNamespace(id="root")))


def test_node_precheck_waits_for_the_locked_root_install_not_a_private_worker_install(tmp_path):
    from types import SimpleNamespace

    from forchat.node_check_entries import NPM_INSTALL
    from forchat.workflows.merge_checks import _needs_install

    (tmp_path / "package.json").write_text('{"devDependencies":{"vitest":"1.0.0"}}')
    (tmp_path / "package-lock.json").write_text("{}")
    commands = [SimpleNamespace(argv=NPM_INSTALL)]
    (tmp_path / ".worktrees/a/node_modules").mkdir(parents=True)
    assert _needs_install(tmp_path, {"script": "tests/run.test.ts"}, commands)
    assert not _needs_install(tmp_path, {"script": "tests/run.py"}, commands)
    assert not _needs_install(tmp_path, {"script": "tests/run.test.ts"}, [])
    assert _needs_install(tmp_path, {"script": "tests/run.test.ts", "args": ["vitest", "run"]}, [])
    (tmp_path/"tests").mkdir()
    (tmp_path/"tests/run.test.ts").write_text("import {test} from 'vitest'", encoding="utf8")
    assert _needs_install(tmp_path, {"script":"tests/run.test.ts"}, [])
    assert not _needs_install(tmp_path, {"script":"tests/run.test.ts",
                                         "args":["node","--check","tests/run.test.ts"]}, commands)
    (tmp_path / "node_modules").mkdir()
    assert not _needs_install(tmp_path, {"script": "tests/run.test.ts"}, commands)


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node toolchain")
def test_missing_manifest_defers_only_checks_with_external_dependencies(tmp_path):
    script = "import {statSync} from 'node:fs'; if(statSync('.git').isDirectory()) await import('./service.mjs')"
    needs = check("core", ["test-core.mjs", "service.mjs"], inputs=[])
    needs[1]["check_scope"]["checks"][0]["script"] = "test-core.mjs"
    independent = check("storage", ["test-storage.mjs"], inputs=[])
    independent[1]["check_scope"]["checks"][0]["script"] = "test-storage.mjs"
    rt, root = _run(tmp_path, {
        "n001-root": [[start("core", "storage")], [wait("n002-work")], [wait("n003-work")], [STOP]],
        "n002-work": [_write_and_commit("core", {
            "test-core.mjs": script, "service.mjs": "import helper from 'not-yet-merged-package';"
        }), [needs], [_report("core")]],
        "n003-work": [_write_and_commit("storage", {"test-storage.mjs": "import assert from 'node:assert'; assert.ok(1)"}),
                      [independent], [_report("storage")]],
    })
    try:
        assert not rt.log.query(type="worker_followup_requested")
        (waiting,) = rt.log.query(type="merge_check_waiting")
        assert waiting["owner"] == "n002-work" and not waiting["setup"]
        (passed,) = rt.log.query(type="merge_check_result")
        assert passed["owner"] == "n003-work" and passed["status"] == "passed"
        assert not root.check_receipt
    finally:
        rt.log.close()


@pytest.mark.skipif(not shutil.which("npm") or not shutil.which("node"), reason="needs Node toolchain")
@pytest.mark.parametrize("concurrent_delivery", [False, True])
def test_install_for_a_ready_check_can_interrupt_join(tmp_path, concurrent_delivery, monkeypatch):
    import json
    import threading

    from forchat.node_check_entries import NPM_INSTALL
    from forchat.primitives.store import EventLog

    unblocked = threading.Event()
    other_done = threading.Event()
    root_calls = []
    original = EventLog.append

    def append(log, kind, *args, **kwargs):
        result = original(log, kind, *args, **kwargs)
        if kind == "worker_done" and kwargs.get("worker_id") == "n003-work":
            other_done.set()
        return result

    monkeypatch.setattr(EventLog, "append", append)

    def before(system):
        if "你的 worker id 是 n003-work" in system and not unblocked.is_set():
            unblocked.wait(35)
        if "你的 worker id 是 n001-root" in system:
            root_calls.append(1)
            if len(root_calls) == 3 and concurrent_delivery:
                unblocked.set()
                assert other_done.wait(25)
            if len(root_calls) == 4:
                unblocked.set()

    # The workspace uses only a local package, no remote dependency.
    package = {"name": "demo", "version": "1.0.0", "dependencies": {"probe": "file:probe"}}
    lock = {
        "name": "demo",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {
            "": package,
            "probe": {"version": "1.0.0"},
            "node_modules/probe": {"resolved": "probe", "link": True},
        },
    }
    files = {
        "package.json": json.dumps(package),
        "package-lock.json": json.dumps(lock),
        "probe/package.json": '{"name":"probe","version":"1.0.0"}',
        ".gitignore": "node_modules/\n",
        "test_entry.mjs": "import fs from 'node:fs'; if (fs.statSync('.git').isDirectory() && "
        "!fs.existsSync('node_modules/probe/package.json')) process.exit(1)",
    }
    entry = check("entry", ["test_entry.mjs"], inputs=[])
    entry[1]["check_scope"]["checks"][0]["script"] = "test_entry.mjs"
    report = _report("entry")
    report[1]["delivery_commands"] = [list(NPM_INSTALL)]
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [
                [start("entry", "other")],
                [("wait", {"until": "all"})],
                [("bash", {"command": list(NPM_INSTALL)})],
                [("wait", {"until": "all"})],
                [STOP],
            ],
            "n002-work": [_write_and_commit("entry", files), [entry], [report]],
            "n003-work": [
                _write_and_commit("other", {"test_other.py": "assert True"}),
                [check("other", ["test_other.py"])],
                [_report("other")],
            ],
        },
        before_turn=before,
    )
    try:
        (pending,) = rt.log.query(type="merge_check_waiting")
        (early,) = rt.log.query(type="merge_check_result")
        (other,) = rt.log.query(type="worker_done", worker_id="n003-work")
        assert pending["ts"] < early["ts"]
        assert (other["ts"] < early["ts"]) == concurrent_delivery
        assert early["status"] == "passed" and not root.check_receipt
        assert not rt.log.query(type="worker_followup_requested")
    finally:
        rt.log.close()
