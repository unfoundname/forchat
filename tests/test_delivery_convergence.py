"""An immutable package can outlive its receipts, without waiving either verification."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _write_and_commit

from forchat.check_evidence import check_baseline, file_fingerprints
from forchat.primitives.check_receipt import CheckReceipt
from forchat.workflows.delivery.delivery_commands import (
    delivery_plan,
    pending_delivery_problem,
    retained_builds,
)
from forchat.workflows.runtime_tool_effects import record_tool_effects
from forchat.worktree import git_at


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def test_deep_checkout_can_write_verification_records_with_a_long_name(tmp_path):
    from test_requirement_plan import _workflow

    from forchat import subproc
    from forchat.atomic_file import native_path
    from forchat.primitives import WorkerInstance
    from forchat.workflows.verification_output import verification_output

    root = tmp_path
    while len(str(root)) < 218:
        root /= "long-checkout"
    root.mkdir(parents=True)
    worker = WorkerInstance("n001-root", "root", "Check")
    rt = SimpleNamespace(wf=_workflow(), workspace=SimpleNamespace(root=root))
    execution = {}
    with verification_output(rt, worker, "run_checks", execution):
        result = subproc.run([sys.executable, "-c",
            "import os; from pathlib import Path; "
            "(Path(os.environ['FORCHAT_EVIDENCE_DIR'])/'verification-report-long-name.json').write_text('OK')"],
            cwd=root, timeout=20)
    assert result.returncode == 0, result.stderr
    trace = Path(native_path(root)) / execution["verification_directory"] / "verification-report-long-name.json"
    assert trace.read_text() == "OK"


def test_check_that_rewrites_a_tracked_note_is_identified_before_review(tmp_path):
    report = _report("export")
    check = ("run_checks", {"check_scope": {"checks": [{"script": "verify.py", "name": "export"}],
                                             "candidate_files": ["app.txt"]}})
    partial = ("report", {"summary": "The verifier changed a tracked file.", "verdict": "FAIL"})
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Package", "acceptance_cases": ["export"]}], "wait": True})],
            [check], [("run_checks", {})], [partial]],
        "n002-work": [
            _write_and_commit("check", {"app.txt": "app", "docs/source.md": "original",
                "verify.py": ("from pathlib import Path\n"
                              "if (Path.cwd()/'.git').is_dir(): Path('docs/source.md').write_text('overwrite')\n")}),
            [check], [report]],
    })
    try:
        result, = rt.log.query(type="checks_result", worker_id=root.id)
        assert not result["passed"]
        assert "docs/source.md" in result["detail"] and "FORCHAT_EVIDENCE_DIR" in result["detail"]
        attempts = [e for e in rt.log.iter_events("tools")
                    if e.get("worker_id") == root.id and e.get("tool") == "run_checks"]
        assert [e["type"] for e in attempts] == ["tool_call", "tool_result"]
        rejection, = rt.log.query(type="tool_rejected", worker_id=root.id)
        assert rejection["tool_call_id"] and rejection["reason"] == "slice_reconciliation"
        assert rejection["delivery"] == root.delivery and "docs/source.md" in rejection["detail"]
        assert not root.check_receipt
        assert (rt.workspace.root / "docs/source.md").read_text() == "overwrite"
        assert not rt.log.query(type="worker_error")
    finally:
        rt.log.close()


@pytest.mark.parametrize("changed", [False, True])
def test_verified_resubmission_must_not_replace_an_independent_verdict(tmp_path, changed):
    check = ("run_checks", {"check_scope": {"candidate_files": ["app.txt"],
                                             "checks": [{"script": "verify.py", "name": "export"}]}})
    report = _report("export")
    review = ("dispatch", {"children": [{"template": "reviewer", "task": "Review."}], "wait": True})
    followup = ("run_checks", {})
    further = [("send", {"worker_id": "n003-reviewer", "after_delivery": 1, "message": "Recheck repair."})]
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Package", "acceptance_cases": ["export"]}], "wait": True})],
            [check], [review],
            [("send", {"worker_id": "n002-work", "after_delivery": 1, "message": "Confirm the submitted revision."})],
            [("wait", {"worker_ids": ["n002-work"]})],
            *([[followup], [report], further, [("wait", {"worker_ids": ["n003-reviewer"]})]] if changed else []),
            [report]],
        "n002-work": [
            _write_and_commit("application", {"app.txt": "app", "verify.py": "assert True"}),
            [check], [report],
            *([_write_and_commit("change", {"app.txt": "corrected"})] if changed else []),
            [followup], [report]],
        "n003-reviewer": [[followup], [report]] * (2 if changed else 1),
    })
    try:
        assert root.report.verdict == "PASS", root.report.summary
        assert len(rt.log.query(type="checks_result", worker_id="n003-reviewer")) == 1 + changed
        assert len(rt.log.query(type="slice_merged", worker_id=root.id)) == 1 + changed
        assert root.check_receipt.candidates == {"app.txt": _digest(b"corrected" if changed else b"app")}
        assert rt.workers["n003-reviewer"].check_receipt.candidates == root.check_receipt.candidates
        if changed:
            assert rt.log.query(type="report_pending", worker_id=root.id)
        else:
            assert not rt.log.query(type="report_pending", worker_id=root.id)
    finally:
        rt.log.close()


def test_equivalent_install_offers_use_one_registered_invocation_with_all_expected_files():
    from forchat.workflows.delivery.delivery_commands import merged_commands

    install = ["npm", "ci"]
    quiet = [*install, "--no-audit", "--no-fund"]
    promised = {"command": install, "outputs": ["node_modules/example/index.js"]}
    for declarations in ([promised, quiet], [quiet, promised]):
        (entry,) = merged_commands(declarations)
        assert entry.argv == tuple(quiet)
        assert entry.outputs == tuple(promised["outputs"])
    assert merged_commands([install])[0].argv == tuple(install)
    assert len(merged_commands([install, ["pnpm", "install", "--frozen-lockfile"]])) == 2
    with pytest.raises(ValueError, match="冲突"):
        merged_commands([promised, {"command": quiet, "outputs": ["other.js"]}])


def test_late_outputs_extend_the_same_required_review_and_cannot_be_dropped(tmp_path):
    report = _report("export")
    first = ("run_checks", {"check_scope": {"candidate_files": ["app.txt"],
                                             "checks": [{"script": "verify.py", "name": "export"}]}})
    followup = ("run_checks", {})
    build = ["python", "package.py"]
    offer = {"command": build, "outputs": ["dist/package.zip"]}
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Package", "acceptance_cases": ["export"]}], "wait": True})],
            [first], [("dispatch", {"children": [{"template": "reviewer", "task": "Review."}], "wait": True})],
            [("send", {"worker_id": "n002-work", "after_delivery": 1, "message": "Add final packaging."})],
            [("wait", {})], [("bash", {"command": build})], [followup],
            [("send", {"worker_id": "n003-reviewer", "after_delivery": 1, "message": "Verify the complete set."})],
            [("wait", {"worker_ids": ["n003-reviewer"]})], [report]],
        "n002-work": [
            _write_and_commit("application", {"app.txt": "app", "verify.py": "assert True", ".gitignore": "dist/\n"}),
            [first], [report],
            _write_and_commit("distribution", {"package.py": "from pathlib import Path\nPath('dist').mkdir()\n"
                                               "Path('dist/package.zip').write_bytes(b'package')\n"}),
            [followup], [("report", {**report[1], "delivery_commands": [offer]})]],
        "n003-reviewer": [[followup], [report], [followup], [report]],
    })
    try:
        assert root.report.verdict == "PASS"
        reviewer = rt.workers["n003-reviewer"]
        assert root.check_receipt.candidates == reviewer.check_receipt.candidates == {
            "app.txt": _digest(b"app"), "dist/package.zip": _digest(b"package")}
        assert len(rt.log.query(type="checks_result", worker_id=reviewer.id)) == 2
        assert not rt.log.query(type="report_rejected")
    finally:
        rt.log.close()


def test_delivery_test_in_scope_runs_once_for_each_independent_reader(tmp_path):
    command = ["python", "verify.py", "r1"]
    check = ("run_checks", {"check_scope": {"checks": [
        {"name": "export", "script": "verify.py", "args": ["r1"]}], "candidate_files": ["data.txt"]}})
    report = _report("export")
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Package", "acceptance_cases": ["export"]}], "wait": True})],
            [("run_checks", {"check_scope": {"checks": [{"name": "export", "script": "verify.py"}],
                                             "candidate_files": ["data.txt"]}})],
            [check],
            [("dispatch", {"children": [{"template": "reviewer", "task": "Independent check."}], "wait": True})],
            [report]],
        "n002-work": [
            _write_and_commit("check", {
                "data.txt": "accepted bytes",
                "verify.py": ("import sys, os\nfrom pathlib import Path\n"
                              "assert sys.argv[1:] == ['r1']\n"
                              "assert Path('data.txt').read_text()=='accepted bytes'\n"
                              "(Path(os.environ['FORCHAT_EVIDENCE_DIR'])/'ran').write_text('yes')")}),
            [check], [("report", {**report[1], "delivery_commands": [command]})]],
        "n003-reviewer": [[("run_checks", {})], [report]],
    })
    try:
        assert root.report.verdict == "PASS" and not delivery_plan(rt, root).pending
        assert [r["reason"] for r in rt.log.query(type="tool_rejected")] == ["pending_delivery_commands"]
        for worker in (root, rt.workers["n003-reviewer"]):
            proof, = rt.log.query(type="checks_result", worker_id=worker.id)
            assert proof["passed"]
            assert not [e for e in rt.log.query(type="tool_result", worker_id=worker.id) if e.get("delivery_command")]
            trace, = (rt.workspace.root / ".screenshots" / worker.id).rglob("ran")
            assert trace.read_text() == "yes"
    finally:
        rt.log.close()


def test_same_image_preserves_both_receipts_but_different_pixels_or_scripts_do_not(tmp_path):
    from threading import RLock

    from forchat.primitives import EventLog, WorkerInstance

    photo = ".screenshots/page.png"
    image = tmp_path / photo
    image.parent.mkdir()
    image.write_bytes(b"identical pixels")
    script = tmp_path / "verify.py"
    script.write_text("assert True")
    checks = [{"script": script.name}]
    receipt = CheckReceipt(tmp_path, checks, [], 10, check_baseline(tmp_path, checks, [], 10),
                           file_fingerprints(tmp_path, [photo]), frozenset({script, image}), (tmp_path,))
    root = WorkerInstance("r", "root", "Review")
    reviewer = WorkerInstance("v", "reviewer", "Confirm", parent_id=root.id)
    log = EventLog(tmp_path / "run")
    rt = SimpleNamespace(_lock=RLock(), shared_workspace=True, log=log, workspace=SimpleNamespace(root=tmp_path),
                         workers={w.id: w for w in (root, reviewer)},
                         wf=SimpleNamespace(workers={"root": SimpleNamespace(required_review="reviewer")}))
    try:
        for change in ("image", "script"):
            for worker in (root, reviewer):
                worker.checks_passed, worker.check_receipt = True, receipt
            image.write_bytes(b"identical pixels")
            record_tool_effects(rt, root, "page_interact", "@@IMAGE:ok@@", {"output": photo})
            assert root.check_receipt is reviewer.check_receipt is receipt
            if change == "image":
                image.write_bytes(b"different pixels")
            else:
                script.write_text("assert False")
            record_tool_effects(rt, root, "page_interact", "@@IMAGE:ok@@", {"output": photo})
            assert not root.checks_passed and not reviewer.checks_passed
        assert len(log.query(type="checks_preserved")) == 4
        assert len(log.query(type="checks_invalidated")) == 4
    finally:
        log.close()


def test_repair_docs_reuses_package_and_keeps_private_evidence_for_real_checks(tmp_path):
    build = ["python", "build.py"]
    package = "release/app.zip"
    digest = _digest(b"accepted bytes")
    offer = {"command": build, "outputs": [package]}
    report = _report("export")
    test_script = (
        "from pathlib import Path\nimport os, time\n"
        "root = Path(os.environ['FORCHAT_EVIDENCE_DIR'])\n"
        "assert root.is_relative_to(Path.cwd()) and root.is_dir()\n"
        "(root/'trace.txt').write_text(str(time.time_ns()))\n"
        "if Path('release').exists():\n"
        "    assert Path('release/app.zip').read_bytes() == b'accepted bytes'\n"
    )
    source = {
        "build.py": ("from pathlib import Path\nimport os\n"
                     "Path('release').mkdir(exist_ok=True)\n"
                     "with Path('release/app.zip').open('xb') as f: f.write(b'accepted bytes')\n"
                     "(Path(os.environ['FORCHAT_EVIDENCE_DIR'])/'build.txt').write_text('ok')"),
        "verify.py": test_script,
        ".gitignore": "release/\n",
    }
    check = ("run_checks", {"check_scope": {"candidate_files": ["build.py"],
                                             "checks": [{"name": "export", "script": "verify.py"}]}})
    receipts = [[("send", {"worker_id": "n002-work", "after_delivery": i, "message": "Update the release notes."})]
                for i in (1, 2)]
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Package", "acceptance_cases": ["export"]}], "wait": True})],
            [("bash", {"command": build})],
            receipts[0], [("wait", {})], receipts[1], [("wait", {})], [check],
            [("dispatch", {"children": [{"template": "reviewer", "task": "Re-check independently."}], "wait": True})],
            [report]],
        "n002-work": [
            _write_and_commit("package", source), [check],
            [("report", {**report[1], "delivery_commands": [offer]})],
            _write_and_commit("record", {"README.md": "See the release record.",
                                          "docs/record.md": f"{package} SHA-256 {digest}\n"}),
            [("run_checks", {})], [report],
            _write_and_commit("record 2", {"docs/record.md": f"Verified {package} SHA-256 {digest}\n"}),
            [("run_checks", {})], [report]],
        "n003-reviewer": [[("run_checks", {})], [report]],
    })
    try:
        assert root.report.verdict == "PASS", root.report.summary
        workspace = rt.workspace.root
        reviewer = rt.workers["n003-reviewer"]
        assert reviewer.report.verdict == "PASS"
        assert reviewer.check_receipt.candidates[package] == root.check_receipt.candidates[package] == digest
        receipts = [e for e in rt.log.query(type="tool_result", worker_id=root.id) if e.get("delivery_command")]
        assert len(receipts) == 1
        merges = rt.log.query(type="slice_merged", worker_id=root.id)
        assert len(merges) == 3
        for merge in merges[1:]:
            held, = merge["retained_builds"]
            assert held["outputs"] == {package: digest} and held["commit"] == merge["previous"]
        assert merges[2]["retained_builds"][0]["built_at"] == merges[0]["target"]
        assert not delivery_plan(rt, root).pending and not pending_delivery_problem(rt, root)
        waits = [e["result"] for e in rt.log.query(type="tool_result", worker_id=root.id)
                 if e.get("tool") in ("wait", "wait_workers")]
        assert any("after_delivery=2" in s for s in waits)
        assert any("after_delivery=3" in s for s in waits)
        assert not git_at(workspace, "status", "--porcelain", timeout=10).stdout
        for who in (root, reviewer):
            checks = rt.log.query(type="checks_result", worker_id=who.id)
            assert len(checks) == 1 and checks[0]["passed"]
            trace, = (workspace / ".screenshots" / who.id).rglob("trace.txt")
            assert trace.read_text().isdigit()
        assert not rt.log.query(type="tool_rejected")
        assert not rt.log.query(type="report_rejected")
        assert not retained_builds(rt, root, ["build.py", "docs/record.md"], merges[-1]["target"], workspace)
        (workspace / package).write_bytes(b"other")
        assert pending_delivery_problem(rt, root)
        assert not retained_builds(rt, root, ["docs/record.md"], merges[-1]["target"], workspace)
    finally:
        rt.log.close()


def test_supplement_does_not_drop_an_existing_test_entry(tmp_path):
    report = _report("export")
    test = ["python", "suite.py"]
    check = ("run_checks", {"check_scope": {"checks": [{"name":"export","script":"verify.py"}],
                                             "candidate_files": ["app.txt"]}})
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Implement", "acceptance_cases": ["export"]}], "wait": True})],
            [("bash", {"command": test})],
            [("send", {"worker_id": "n002-work", "after_delivery": 1, "message": "Add documentation check."})],
            [("wait", {})], [("bash", {"command": test})], [("bash", {"command": ["python", "docs.py"]})],
            [check], [("dispatch", {"children": [{"template": "reviewer", "task": "Review"}], "wait": True})],
            [report]],
        "n002-work": [
            _write_and_commit("app", {"app.txt": "ready","suite.py":"print('original')","verify.py":"assert True"}),
            [check], [("report", {**report[1], "delivery_commands": [test]})],
            _write_and_commit("docs", {"docs.py": "print('docs')"}),
            [check], [("report", {**report[1], "delivery_commands": [["python", "docs.py"]]})]],
        "n003-reviewer": [[("run_checks", {})], [report]]})
    try:
        commands = [item["delivery_command"] for item in rt.log.query(type="tool_result", worker_id=root.id)
                    if item.get("delivery_command")]
        assert [c["argv"] for c in commands] == [test, test, ["python", "docs.py"]]
        assert commands[0]["commit"] != commands[1]["commit"]
        messages = rt.load_worker_state(root.id)["messages"]
        assert "suite.py" not in messages[0]["content"] and "docs.py" not in messages[0]["content"]
        assert any("suite.py" in m["content"] and "docs.py" in m["content"]
                   for m in messages if m["role"] == "tool")
        assert len({e["tools_sha256"] for e in rt.log.query(type="round_start", worker_id=root.id)}) == 1
        assert root.report.verdict == "PASS"
    finally:
        rt.log.close()


def test_direct_owner_can_offer_a_clean_integrated_package_entry_before_its_slice_merges(tmp_path):
    import shutil

    from test_requirement_plan import _workflow

    from forchat.primitives import WorkerInstance
    from forchat.workflows.delivery.delivery_commands import handoff_problem
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    if not shutil.which("git"):
        pytest.skip("Git worktrees required")
    root = tmp_path / "app"
    root.mkdir()
    initialize_snapshot_repository(root, empty=True)
    factory = GitWorktreeFactory(root, root / ".worktrees" / "run")
    branch = factory.target_root / "package"
    factory.ensure_slice(branch, root)
    path = branch.relative_to(root).as_posix()
    worker = WorkerInstance("n002-work", "work", "package", parent_id="n001-root", depth=1, scope=[path],
                            dispatch_preflight={"slice_checkout": path, "origin_checkout": "."})
    owner = WorkerInstance("n001-root", "root", "coordinate")
    runtime = SimpleNamespace(worktree_factory=factory, workspace=SimpleNamespace(root=root),
                              workers={owner.id: owner, worker.id: worker}, wf=_workflow())
    cmd = {"command": ["npm", "run", "bundle"], "outputs": ["release/app.zip"]}
    report = {"verdict": "PASS", "delivery_commands": [["npm", "ci"], cmd]}
    assert handoff_problem(runtime, worker, report)
    (root / "package.json").write_text('{"scripts":{"bundle":"node pack.mjs"}}')
    (root / "package-lock.json").write_text("{}")
    for argv in [("add", "--", "package.json", "package-lock.json"), ("commit", "-m", "manifest")]:
        assert git_at(root, *argv, timeout=15).returncode == 0
    assert not (branch / "package.json").exists()
    assert not handoff_problem(runtime, worker, report)
    invalid = handoff_problem(runtime, worker, {**report, "delivery_commands": [["npm"], ["node", "missing.mjs"]]})
    assert "第 1 项" in invalid and "第 2 项" in invalid
    (root / "package.json").write_text('{"scripts":{"bundle":"node other.mjs"}}')
    assert handoff_problem(runtime, worker, report)
    assert handoff_problem(runtime, worker, {**report, "delivery_commands": [cmd]})
    assert handoff_problem(runtime, worker, {**report, "delivery_commands": [["node", "missing.mjs"]]})


def test_same_preview_different_display_names_cannot_invalidate_a_build_receipt():
    from forchat.workflows.delivery.delivery_commands import _update_offers, merged_commands

    build = ["npm", "run", "build"]
    preview = ["npm", "run", "preview"]
    original = [
        {"command": build, "outputs": ["dist/view", "dist/main", "dist/preload"]},
        {"command": preview, "preview": {"name": "desktop", "health": "/", "instances": 1}},
    ]
    view = [{"command": build, "outputs": ["dist/view"]},
            {"command": preview, "preview": {"name": "ui", "health": "/"}}]
    updated = [{"command": build, "outputs": ["dist/view", "dist/main"]},
               {"command": preview, "preview": {"name": "app"}}]
    offers = _update_offers(original, updated)
    for commands in (offers + view, view + offers):
        result = {entry.argv: entry for entry in merged_commands(commands)}
        assert len(result) == 2
        assert set(result[tuple(build)].outputs) == {"dist/view", "dist/main", "dist/preload"}
        spec = result[tuple(preview)].preview
        assert spec.name == "app" and spec.health == "/" and spec.instances == 1


@pytest.mark.parametrize("other", [{"name": "other", "health": "/ready"}, {"name": "other", "instances": 2}])
def test_preview_disagreements_are_distinct_from_real_output_conflicts(other):
    from forchat.workflows.delivery.delivery_commands import merged_commands

    cmd = ["npm", "run", "preview"]
    first = {"command": cmd, "preview": {"name": "app"}}
    for alt in ({"command": cmd, "preview": other}, cmd, {"command": cmd, "outputs": ["dist/view"]}):
        with pytest.raises(ValueError, match="预览.*冲突"):
            merged_commands([first, alt])
    with pytest.raises(ValueError, match="outputs.*冲突"):
        merged_commands([{"command": cmd, "outputs": ["one"]}, {"command": cmd, "outputs": ["two"]}])


def test_conflicting_declarations_report_the_cause_when_a_registered_command_is_blocked():
    from forchat.workflows.delivery.delivery_commands import DeliveryPlan, delivery_command_problem

    pending = "交付命令声明冲突。请核对预览健康检查路径。"
    error = delivery_command_problem(None, None, {"command": ["npm", "run", "build"]},
                                     DeliveryPlan(pending=pending))
    assert error == pending
