"""A build may record its digests, never adopt arbitrary commits or skip review."""
import hashlib
import shutil

import pytest
from test_requirement_plan import _workflow

from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider
from forchat.tool_bridge import build
from forchat.workflows.delivery.delivery_commands import _history
from forchat.workflows.slice_reconciliation import before_integration
from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="Git required")


@pytest.fixture
def candidate(tmp_path):
    tree = tmp_path / "project"
    tree.mkdir()
    (tree / "main.py").write_text("print(1)")
    (tree / ".gitignore").write_text("out/\n.worktrees/\n")
    initialize_snapshot_repository(tree)
    factory = GitWorktreeFactory(tree, tree / ".worktrees")
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path / "events", external_tools=build(),
                 workspace=RunWorkspace.at(tree), worktree_factory=factory)
    try:
        root = rt._create_worker("root", "Package", None, 0)
        rt._root_id = root.id
        base = factory.revision(tree)
        root.dispatch_preflight = {"integration_base": base}
        yield rt, root, base, tree
    finally:
        rt.log.close()


def commit(tree, *paths):
    for argv in [("add", "--", *paths), ("commit", "-m", "record")]:
        assert git_at(tree, *argv, timeout=15).returncode == 0
    return GitWorktreeFactory.revision(tree)


def issue(candidate, fault=""):
    rt, root, base, tree = candidate
    argv = ["python", "main.py"]
    fields = dict(worker_id=root.id, delivery=1, tool="bash", tool_call_id="build")
    rt.log.append("tool_call", **fields, arguments={"command": argv})
    (tree / "out").mkdir()
    output = tree / "out/artifact.zip"
    output.write_bytes(b"artifact")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    body = f"Build {base}\nout/artifact.zip {digest}\n"
    if fault == "wrong_digest":
        body = body.replace(digest, "a" * 64)
    if fault == "no_base":
        body = body.replace(base, "not recorded")
    doc = tree / ("README.md" if fault=="readme" else "record.md")
    doc.write_text(body)
    if fault == "hidden_source":
        (tree / "main.py").write_text("print(2)")
        first = commit(tree, "record.md", "main.py")
        (tree / "main.py").write_text("print(1)")
    else:
        first = commit(tree, doc.name)
    doc.write_text(body + f"First record {first}\n")
    tip = commit(tree, doc.name, "main.py")
    if fault == "changed_bytes":
        output.write_bytes(b"different")
    if fault == "dirty":
        doc.write_text(body + "not committed")
    event = {"commit": base, "argv": argv, "exit_code": 0,
             "outputs": {"out/artifact.zip": digest}, "missing": []}
    if fault == "recorded_head":
        event["observed_head"] = tip
    text = "build completed" if fault in ("unrelated", "recorded_head") else f"build {base} {first} {tip}"
    rt.log.append("tool_result", **fields, passed=fault != "failed", result=text, delivery_command=event)
    return tip, argv


@pytest.mark.parametrize("kind", ["", "recorded_head"])
def test_release_record_attests_only_the_original_build_and_still_needs_review(candidate, kind):
    from forchat.workflows.delivery.delivery_records import reconcile_delivery_record
    rt, root, base, tree = candidate
    tip, argv = issue(candidate, kind)
    assert before_integration(rt, root)
    note = reconcile_delivery_record(rt, root)
    assert tip in note and base in note
    assert not before_integration(rt, root)
    assert not root.check_receipt and not root.report and not root.checks_passed
    assert not reconcile_delivery_record(rt, root)
    assert len(rt.log.query(type="delivery_record_verified")) == 1
    current, _, _, proof = _history(rt, root, ())
    assert current == tip and proof[tuple(argv)]["built_at"] == base
    (tree / "main.py").write_text("print(3)")
    commit(tree, "main.py")
    assert not reconcile_delivery_record(rt, root) and before_integration(rt, root)


@pytest.mark.parametrize("fault", ["hidden_source", "wrong_digest", "no_base", "changed_bytes",
                                   "dirty", "failed", "unrelated", "readme"])
def test_unattributed_or_changed_build_cannot_move_the_accepted_head(candidate, fault):
    from forchat.workflows.delivery.delivery_records import reconcile_delivery_record
    rt, root, base, _ = candidate
    issue(candidate, fault)
    assert not reconcile_delivery_record(rt, root)
    assert not rt.log.query(type="delivery_record_verified")
    assert _history(rt, root, ())[0] == base
    assert before_integration(rt, root)


def test_build_with_record_then_compress_keeps_receipt_and_runs_independent_review(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit

    script = """
from pathlib import Path
from hashlib import sha256
import subprocess

def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True,
                          encoding="utf-8", errors="replace").stdout.strip()

original = git("rev-parse", "HEAD")
Path("out").mkdir()
data = b"built once"
Path("out/app.zip").write_bytes(data)
Path("record.md").write_text(f"Built {original}\\nout/app.zip {sha256(data).hexdigest()}\\n")
git("add", "--", "record.md")
git("commit", "-m", "record")
"""
    check = ("run_checks", {"check_scope": {"checks": [{"name": "export", "script": "check.py"}],
                                              "candidate_files": ["build.py"]}})
    offer = {"command": ["python", "build.py"], "outputs": ["out/app.zip"]}
    report = _report("export")
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Package", "acceptance_cases": ["export"]}], "wait": True})],
            [("bash", {"command": offer["command"]})],
            [("compress", {"ranges": [{"start": 1, "end": 2, "summary": "Built, review remains."}]})],
            [check],
            [("dispatch", {"children": [{"template": "reviewer", "task": "Verify independently."}], "wait": True})],
            [report]],
        "n002-work": [
            _write_and_commit("entry", {"build.py": script, ".gitignore": "out/\n",
                                        "check.py": "from pathlib import Path\nassert Path('build.py').is_file()"}),
            [check], [("report", {**report[1], "delivery_commands": [offer]})]],
        "n003-reviewer": [[("run_checks", {})], [report]],
    })
    try:
        assert root.report.verdict == "PASS", root.report
        record, = rt.log.query(type="delivery_record_verified")
        assert record["target"] == GitWorktreeFactory.revision(rt.workspace.root)
        cut, = rt.log.query(type="context_compacted", worker_id=root.id)
        assert cut["tool_pairs"] == 2 and cut["ts"] > record["ts"]
        reviewer = rt.workers["n003-reviewer"]
        assert reviewer.report.verdict == "PASS"
        assert reviewer.check_receipt.candidates["out/app.zip"] == hashlib.sha256(b"built once").hexdigest()
        assert len([e for e in rt.log.query(type="tool_result", worker_id=root.id) if e.get("delivery_command")]) == 1
    finally:
        rt.log.close()


def test_only_a_successful_locked_install_survives_build_record_changes(candidate):
    from forchat.workflows.delivery.delivery_records import reconcile_delivery_record
    rt, root, base, tree = candidate
    (tree / "node_modules").mkdir()
    install = ["npm", "ci"]
    for name, argv in [("install", install), ("run", ["npm", "test"])]:
        rt.log.append("tool_result", worker_id=root.id, tool="bash", delivery=1, tool_call_id=name,
                      passed=True, delivery_command={"commit": base, "argv": argv, "exit_code": 0,
                                                     "outputs": {}, "missing": []})
    tip, _ = issue(candidate)
    assert reconcile_delivery_record(rt, root)
    _, _, _, proofs = _history(rt, root, ())
    assert proofs.get(tuple(install)) and ("npm", "test") not in proofs
    rt.log.append("tool_result", worker_id=root.id, tool="bash", delivery=1, tool_call_id="again",
                  passed=False, delivery_command={"commit": tip, "argv": install, "exit_code": 1,
                                                "outputs": {}, "missing": []})
    assert not _history(rt, root, ())[3].get(tuple(install))
