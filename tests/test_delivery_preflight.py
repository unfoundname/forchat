"""Product feedback before packaging must never become final acceptance."""
import json
import shutil

import pytest
from test_merge_checks import STOP, check, start, wait
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _write_and_commit

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires git")


def test_candidate_notice_suggests_only_visible_files_without_changing_the_scope(tmp_path):
    from forchat.check_specs import unavailable_files

    (tmp_path/"vite.config.mjs").write_text("export default {}")
    (tmp_path/"vite.config.key").write_text("must not be suggested")
    candidates = ["vite.config.ts"]
    detail = unavailable_files(tmp_path, candidates)
    assert "vite.config.ts" in detail and "vite.config.mjs" in detail
    assert ".key" not in detail and "must not" not in detail
    assert candidates == ["vite.config.ts"]
    assert "vite.config.mjs" not in unavailable_files(tmp_path, ["../vite.config.ts"])


def test_merged_directory_inputs_expand_at_the_integrated_commit_only(tmp_path):
    probe = """from pathlib import Path
import os
if Path('.git').is_dir():
    assert Path('backend/handler.py').read_text() == 'ready'
    Path(os.environ['FORCHAT_EVIDENCE_DIR'], 'from-merge.txt').write_text('ran')
"""
    rt, root = _run(tmp_path, {
        "n001-root": [[start("view", "service")], [wait("n002-work")], [wait("n003-work")], [STOP]],
        "n002-work": [
            _write_and_commit("view", {"ui.txt":"ok", "test_view.py":probe}),
            [check("view", ["ui.txt"], inputs=["backend", "src/media"])],
            [_report("view")],
        ],
        "n003-work": [
            _write_and_commit("service", {
                "backend/handler.py":"ready", "src/media/parser.py":"pass", "test_service.py":"assert True",
            }),
            [check("service", ["backend/handler.py", "src/media/parser.py"])],
            [_report("service")],
        ],
    })
    try:
        event, = rt.log.query(type="merge_check_result")
        assert event["status"] == "passed" and event["owner"] == "n002-work"
        assert event["commit"] == rt.worktree_factory.revision(rt.workspace.root)
        request, = [r["arguments"] for r in rt.log.iter_events("tools")
                    if r["type"] == "tool_call" and r.get("trigger")=="merge" and r.get("tool") == "run_checks"]
        assert set(request["candidate_files"]) == {"ui.txt", "backend/handler.py", "src/media/parser.py"}
        assert not rt.log.query(type="checks_result", worker_id=root.id)
        assert root.check_receipt is None
    finally:
        rt.log.close()


def test_a_partial_assertion_is_visible_before_packaging_but_not_automatically_blamed_on_author(tmp_path):
    rt, lead = _run(tmp_path, {
        "n001-root": [[start("storage")], [wait("n002-work")], [STOP]],
        "n002-work": [
            _write_and_commit("storage", {"store.txt":"42", "test_storage.py":"print('only a fixture')"}),
            [check("storage", ["store.txt"], inputs=[])],
            [("report", {**_report("storage")[1], "integration_required":{"storage":"Read back from a real client."}})],
        ],
    })
    try:
        probe, = rt.log.query(type="merge_check_result")
        assert probe["status"] == "incomplete" and probe["missing"] == ["storage"]
        text = next(r["result"] for r in rt.log.iter_events("tools")
                    if r.get("tool") == "wait" and r["type"] == "tool_result")
        assert "缺少逐项联调结果" in text and "storage" in text
        assert not rt.log.query(type="worker_followup_requested") and not lead.check_receipt
    finally:
        rt.log.close()


@pytest.mark.parametrize("needs_archive", [False, True])
def test_preview_only_waits_for_its_own_input_not_every_output_from_the_owner(tmp_path, needs_archive):
    build = ["python", "build.py"]
    ship = ["python", "package.py"]
    offer = _report("preview")
    inputs = ["release/app.zip"] if needs_archive else []
    rt, root = _run(tmp_path, {
        "n001-root": [
            [start("preview")], [wait("n002-work")],
            [("bash", {"command":build})], [("bash", {"command":ship})], [STOP],
        ],
        "n002-work": [
            _write_and_commit("preview", {
                "test_preview.py": "from pathlib import Path\nassert Path('dist.txt').exists()\n",
                "build.py": "from pathlib import Path\nPath('dist.txt').write_text('built')\n",
                "package.py": ("from pathlib import Path\nPath('release').mkdir(exist_ok=True)\n"
                               "Path('release/app.zip').write_text('shipped')\n"),
                ".gitignore": "release/\ndist.txt\n",
            }),
            [("bash", {"command":build}), ("write", {"path":"release/app.zip", "content":"local fixture"})],
            [check("preview", ["build.py", "release/app.zip"], inputs=inputs)],
            [("report", {**offer[1], "delivery_commands":[
                {"command":build, "outputs":["dist.txt"]}, {"command":ship, "outputs":["release/app.zip"]},
            ]})],
        ],
    })
    try:
        probes = rt.log.query(type="merge_check_result")
        setup, release = [r for r in rt.log.query(type="tool_result", worker_id=root.id)
                          if r.get("delivery_command")]
        assert len(probes) == 1 and probes[0]["status"] == "passed"
        assert setup["ts"] < probes[0]["ts"]
        assert (release["ts"] < probes[0]["ts"]) == needs_archive
        assert not root.check_receipt
    finally:
        rt.log.close()


@pytest.mark.parametrize("observed", [True, False])
def test_build_reports_missing_handoff_before_packaging_without_faking_a_failed_command(tmp_path, observed):
    name = "compile"
    command = ["python", "build.py"]
    observation = 'FORCHAT_INTEGRATION=' + json.dumps({"case":name, "entry":"compiler", "observed":"two files"})
    report = _report(name)[1]
    code = "from pathlib import Path\nPath('out').write_text('done')\n"
    if observed:
        code += f"print({observation!r})\n"
    rt, root = _run(tmp_path, {
        "n001-root": [[start(name)], [wait("n002-work")], [("bash", {"command":command})], [STOP]],
        "n002-work": [
            _write_and_commit("compile", {"build.py":code, "package.py":"raise AssertionError('do not pack')",
                                          ".gitignore":"out\n"}),
            [("run_checks", {"checks":[{"name":"local", "covers":[name], "script":"build.py", "on_merge":False}],
                             "candidate_files":["build.py"]})],
            [("report", {**report, "integration_required":{name:"Verify the integrated build."},
                         "delivery_commands":[{"command":command,"outputs":["out"]},
                                              {"command":["python","package.py"],"outputs":["release/app.zip"]}]})],
        ],
    })
    try:
        handoff = next(r["result"] for r in rt.log.iter_events("tools")
                       if r.get("tool") == "wait" and r["type"] == "tool_result")
        assert "未登记合入预检" in handoff and "compile" in handoff
        call, = [r for r in rt.log.iter_events("tools")
                 if r["type"] == "tool_result" and r.get("delivery_command")]
        assert call["action_result"] == "passed" and call["delivery_command"]["exit_code"] == 0
        preflight = call["delivery_command"]["preflight"]
        assert preflight["missing"] == ([] if observed else [name])
        assert preflight["observed"] == ([name] if observed else [])
        assert ("出包前缺少" in call["result"]) != observed
        if not observed:
            assert "n002-work" in call["result"] and "compile" in call["result"]
        assert root.check_receipt is None and not rt.log.query(type="worker_followup_requested")
    finally:
        rt.log.close()
