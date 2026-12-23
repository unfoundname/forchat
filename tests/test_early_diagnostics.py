"""A signed compiler probe can give feedback before the package exists."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_requirement_plan import _workflow

from forchat.workflows.merge_checks import offered_checks


def offer(
    root, scripts, *, argv=None, extra=False, entry="package.json", private=False, declared=False, covered=True
):
    tree = Path(".worktrees/batch/slot")
    work = root / tree
    work.mkdir(parents=True, exist_ok=True)
    (work / "package.json").write_text(json.dumps({"scripts": scripts}), encoding="utf8")
    (work / "tsconfig.json").write_text("{}", encoding="utf8")
    check = {
        "name": "types",
        "covers": ["build"],
        "script": (tree / entry).as_posix(),
        "cwd": tree.as_posix(),
        "args": argv or ["npm", "run", "verify"],
    }
    if not covered:
        check.pop("covers")
    if declared:
        check["on_merge"] = False if declared == "off" else []
    paths = ["package.json", "tsconfig.json"]
    if private:
        paths.append(".evidence/secret.txt")
    if extra:
        paths.remove("tsconfig.json")
    receipt = {
        "delivery": 1,
        "checks": [check],
        "candidate_files": {(tree / p).as_posix(): "hash" for p in paths},
    }
    report = SimpleNamespace(check_receipt=receipt, case_results={"build": {"status": "passed"}})
    worker = SimpleNamespace(
        template="work",
        delivery=1,
        report=report,
        check_scope={},
        dispatch_preflight={"slice_checkout": tree.as_posix()},
    )
    rt = SimpleNamespace(wf=_workflow(), workspace=SimpleNamespace(root=root))
    return offered_checks(rt, worker)


def test_auto_probe_preserves_the_checked_command_but_never_attributes_a_repair(tmp_path):
    options = offer(tmp_path, {"verify": "tsc --noEmit -p tsconfig.json"}, extra=True)
    (scope,) = options["merge_checks"]
    (item,) = scope["checks"]
    assert item["script"] == "package.json" and item["args"] == ["npm", "run", "verify"]
    assert "tsconfig.json" in scope["candidate_files"]
    assert not item.get("covers")
    assert not item.get("on_merge")
    explicit = offer(tmp_path, {"verify": "tsc --noEmit -p tsconfig.json"}, declared=True)
    assert explicit["merge_checks"][0]["checks"][0]["covers"] == ["build"]


def test_direct_signed_compiler_probe_is_also_eligible(tmp_path):
    data = offer(tmp_path, {}, argv=["tsc", "--noEmit", "-p", "tsconfig.json"], entry="tsconfig.json")
    assert data["merge_checks"][0]["checks"][0]["script"] == "tsconfig.json"


@pytest.mark.parametrize(
    "scripts",
    [
        {"verify": "tsc"},
        {"verify": "tsc --noEmit && npm run dist"},
        {"verify": "tsc --noEmit -p tsconfig.json; npm run dist"},
        {"verify": "tsc --noEmit -p tsconfig.json", "preverify": "node post.js"},
        {"verify": "tsc --noEmit", "postverify": "node post.js"},
        {"verify": "node verify.js"},
        {"verify": "tsc --noEmit -p ../tsconfig.json"},
        {"verify": "tsc --noEmit -p .evidence/tsconfig.json"},
        {"verify": "tsc --noEmit -p %OTHER%.json"},
        {"verify": "tsc --noEmit --watch"},
        {"verify": "npm test"},
    ],
)
def test_ambiguous_package_scripts_have_no_implicit_grant(tmp_path, scripts):
    assert "merge_checks" not in offer(tmp_path, scripts)


def test_private_input_and_unmatched_check_do_not_trigger_automatic_execution(tmp_path):
    assert "merge_checks" not in offer(tmp_path, {"verify": "tsc --noEmit"}, private=True)
    assert "merge_checks" not in offer(tmp_path, {"verify": "tsc --noEmit"}, entry="tool.js")
    assert "merge_checks" not in offer(tmp_path, {"verify": "tsc --noEmit"}, argv=["npm", "run", "build"])


def test_covered_committed_test_inputs_are_pinned_as_a_batch(tmp_path):
    entry = "src/forms/__tests__/first.test.mjs"
    peer = "src/forms/__tests__/second.test.mjs"
    options = offer(tmp_path, {}, entry=entry, argv=["node", "--test", entry, peer])
    (scope,) = options["merge_checks"]
    assert set(scope["candidate_files"]) >= {entry, peer}
    assert not scope["checks"][0].get("covers")
    assert "merge_checks" not in offer(tmp_path, {}, entry=entry, argv=["node", "--test", entry, "release.mjs"])
    assert "merge_checks" not in offer(tmp_path, {}, entry=entry, argv=["node", "--test", entry], private=True)
    assert "merge_checks" not in offer(
        tmp_path, {}, entry=entry, argv=["node", "--test", entry], declared="off"
    )


def test_reusing_a_pure_test_entry_requires_named_coverage_and_a_test_path(tmp_path):
    entry = "tests/unit/read.test.ts"
    assert "merge_checks" in offer(tmp_path, {}, entry=entry, argv=["vitest", "run", entry])
    assert "merge_checks" not in offer(tmp_path, {}, entry=entry, argv=["vitest", "run", "tests"])
    assert "merge_checks" not in offer(
        tmp_path, {}, entry="scripts/app.test.mjs", argv=["node", "--test", "scripts/app.test.mjs"]
    )
    assert "merge_checks" not in offer(tmp_path, {}, entry=entry, argv=["node", "--test", entry], covered=False)


def test_explicit_opt_out_keeps_the_self_test_and_never_schedules_a_diagnostic(tmp_path):
    from forchat.check_specs import check_scope_problem

    assert "merge_checks" not in offer(tmp_path, {"verify": "tsc --noEmit"}, declared="off")
    check = {"script": "tests/cpu.test.mjs", "on_merge": False}
    assert check_scope_problem({"checks": [check], "candidate_files": [check["script"]]}) is None
    assert check_scope_problem({"checks": [{**check, "on_merge": True}], "candidate_files": [check["script"]]})


@pytest.mark.skipif(not shutil.which("node") or not shutil.which("git"), reason="requires Node and Git")
@pytest.mark.parametrize("opt_out, probe_first", [(True, False), (False, False), (False, True)])
def test_real_node_test_uses_the_integrated_counterpart_without_issuing_a_receipt(tmp_path, opt_out, probe_first):
    from test_merge_checks import STOP, check, start, wait
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit

    first = "tests/entry.test.mjs"
    second = "tests/peer.test.mjs"
    entry = {"name": "probe", "script": "node", "args": ["--test", first, second], "covers": ["target"]}
    if opt_out:
        entry["on_merge"] = False
    files = {
        first: "import assert from 'node:assert'; assert(true);",
        second: "import fs from 'node:fs'; import assert from 'node:assert';"
        "if(fs.existsSync('service.txt')) assert.equal(fs.readFileSync('service.txt','utf8'),'ready')",
    }
    order = ["n002-work", "n003-work"] if probe_first else ["n003-work", "n002-work"]
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[start("target", "service")], [wait(order[0])], [wait(order[1])], [STOP]],
            "n002-work": [
                _write_and_commit("probe", files),
                [("run_checks", {"checks": [entry], "candidate_files": [first, second]})],
                [_report("target")],
            ],
            "n003-work": [
                _write_and_commit("peer", {"test_service.py": "assert True", "service.txt": "wrong"}),
                [check("service", ["service.txt"])],
                [_report("service")],
            ],
        },
    )
    try:
        events = rt.log.query(type="merge_check_result")
        merges = rt.log.query(type="slice_merged")
        assert [e["owner"] for e in merges] == order
        expected = ["passed", "check_failed"] if probe_first else ["check_failed"]
        assert [e["status"] for e in events] == ([] if opt_out else expected)
        if not opt_out:
            assert events[-1]["commit"] == merges[-1]["target"]
            assert len({e["fingerprint"] for e in events}) == len(expected)
        assert all(rt.workers[k].report.verdict == "PASS" for k in ("n002-work", "n003-work"))
        assert not rt.log.query(type="worker_followup_requested")
        assert not rt.log.query(type="checks_result", worker_id=root.id)
        assert root.check_receipt is None
    finally:
        rt.log.close()


@pytest.mark.skipif(not shutil.which("node") or not shutil.which("git"), reason="requires Node and Git")
def test_runtime_precheck_waits_for_verified_current_compiled_entry_even_when_old_file_exists(tmp_path):
    from test_merge_checks import STOP, start, wait
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit

    setup = ["python", "build.py"]
    report = _report("messages")
    report[1]["delivery_commands"] = [{"command": setup, "outputs": ["dist/main.js"]}]
    local = (
        "run_checks",
        {
            "checks": [{"name": "messages", "script": "tests/message.mjs", "on_merge": []}],
            "candidate_files": ["src/message.ts"],
        },
    )
    project = tmp_path / "project"

    def before(system):
        if "你的 worker id 是 n001-root" in system and not (project / "dist").exists():
            (project / "dist").mkdir()
            (project / "dist/main.js").write_text("old")

    probe = """import fs from 'node:fs'
import assert from 'node:assert/strict'
if (fs.statSync('.git').isDirectory()) assert.equal(fs.readFileSync('dist/main.js','utf8'),'new')
"""
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[start("messages")], [wait("n002-work")], [("bash", {"command": setup})], [STOP]],
            "n002-work": [
                _write_and_commit(
                    "behavior",
                    {
                        "src/message.ts": "new",
                        "tests/message.mjs": probe,
                        "package.json": '{"main":"./dist/main.js"}',
                        "build.py": "from pathlib import Path\nPath('dist/main.js').write_text(Path('src/message.ts').read_text())",
                    },
                ),
                [local],
                [report],
            ],
        },
        seed={".gitignore": "dist/\n"},
        before_turn=before,
    )
    try:
        (probe_event,) = rt.log.query(type="merge_check_result")
        (command,) = [
            r for r in rt.log.query(type="tool_result", worker_id=root.id) if r.get("delivery_command")
        ]
        assert probe_event["status"] == "passed" and probe_event["ts"] > command["ts"]
        assert rt.log.query(type="merge_check_waiting")
        assert not rt.log.query(type="worker_followup_requested")
        assert not root.check_receipt
    finally:
        rt.log.close()
