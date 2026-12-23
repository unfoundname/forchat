"""Probe incomplete check groups without creating approval or poisoning later evidence."""

import shutil

import pytest
from test_followup_scope import assign, full_report, initial, integration
from test_merge_checks import REVIEW, STOP
from test_requirement_coordinator import _run

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git")


def test_manifest_script_and_the_exact_file_entry_check_have_one_identity(tmp_path):
    from forchat.check_specs import prepare_check_scope

    (tmp_path/"package.json").write_text('{"scripts":{"verify:release":"node scripts/verify.mjs"}}')
    (tmp_path/"scripts").mkdir()
    (tmp_path/"scripts/verify.mjs").write_text("console.log('verified')")
    args = ["npm","run","verify:release"]
    def bound(entry):
        return prepare_check_scope({"checks":[{"script":entry,"args":args}],
                                    "candidate_files":["scripts/verify.mjs"]},tmp_path)
    result = bound("scripts/verify.mjs")
    assert result == bound("package.json")
    assert "scripts/verify.mjs" in result["baseline_files"]
    with pytest.raises(ValueError,match="不匹配"):
        bound("scripts/unrelated.mjs")


def subset(index):
    call, args = integration()
    args["check_scope"]["checks"] = [args["check_scope"]["checks"][index]]
    args["check_scope"]["candidate_files"] = [["clip.txt", "app.txt"][index]]
    return call, args


def replies(rt):
    return [
        e["result"]
        for e in rt.log.iter_events("tools")
        if e["type"] == "tool_result" and e["worker_id"] == "n001-root" and e["tool"] == "run_checks"
    ]


def test_bad_candidate_is_identified_before_freeze_and_can_be_corrected_without_new_code(tmp_path):
    bad = integration()
    bad[1]["check_scope"]["candidate_files"].extend(["src/nowhere/index.tsx", "README-not-there.md"])
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[assign()], [bad], [integration()], [REVIEW], [full_report()]],
            "n002-work": initial(),
            "n003-reviewer": [[("run_checks", {})], [full_report()]],
        },
    )
    try:
        first, second = replies(rt)
        assert "src/nowhere/index.tsx" in first and "README-not-there.md" in first
        assert "未冻结" in first and "无需" in first and second.startswith("验收总结果：PASS")
        assert root.report.verdict == "PASS" and len(rt.log.query(type="slice_merged")) == 1
        assert not rt.log.query(type="worker_followup_requested")
    finally:
        rt.log.close()


def test_partial_preflight_is_not_signed_or_accepted_for_review(tmp_path):
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[assign()], [subset(0)], [REVIEW], [STOP]],
            "n002-work": initial(),
        },
    )
    try:
        (first,) = replies(rt)
        assert "预检" in first and "distribution" in first and "@@CHECK_EVIDENCE" not in first
        assert root.check_scope is None and root.check_receipt is None
        assert not rt.log.query(type="checks_result", worker_id=root.id)
        assert rt.log.query(type="spawn_rejected", worker_id=root.id)
        assert len(rt.workers) == 2
    finally:
        rt.log.close()


def test_same_commit_supplement_reexecutes_full_group_and_preserves_independent_review(tmp_path):
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[assign()], [subset(0)], [subset(1)], [REVIEW], [full_report()]],
            "n002-work": initial(),
            "n003-reviewer": [[("run_checks", {})], [full_report()]],
        },
    )
    try:
        assert root.report.verdict == "PASS"
        for who in (root.id, "n003-reviewer"):
            (check,) = rt.log.query(type="checks_result", worker_id=who)
            assert check["passed"] and set(check["check_names"]) == {"media", "distribution"}
            assert set(check["receipt"]["candidate_files"]) == {"clip.txt", "app.txt"}
        assert "预检" in replies(rt)[0]
    finally:
        rt.log.close()


def test_old_or_failed_subset_cannot_complete_a_new_candidate(tmp_path):
    # Changing the revision invalidates the incomplete plan as well as its data.
    from test_requirement_driven import _report, _write_and_commit

    fix = ("send", {"worker_id": "n002-work", "message": "Update clip.txt", "acceptance_cases": ["media"]})
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[assign()], [subset(0)], [fix], [("wait", {})], [subset(1)], [STOP]],
            "n002-work": [
                *initial(),
                _write_and_commit("change", {"clip.txt": "v2"}),
                [subset(0)],
                [_report("media")],
            ],
        },
    )
    try:
        assert len(rt.log.query(type="slice_merged")) == 2
        assert "media" in replies(rt)[-1] and "预检" in replies(rt)[-1]
        assert root.check_scope is None and root.check_receipt is None
    finally:
        rt.log.close()


def test_probe_cannot_authorize_uncommitted_code(tmp_path):
    bad = subset(0)
    bad[1]["check_scope"]["checks"][0]["script"] = "not-committed.py"
    marker = tmp_path / "unsafe"

    def before(system):
        if "你的 worker id 是 n001-root" in system:
            file = tmp_path / "project/not-committed.py"
            file.write_text(f"from pathlib import Path\\nPath({str(marker)!r}).touch()", encoding="utf8")

    rt, root = _run(
        tmp_path,
        {"n001-root": [[assign()], [bad], [STOP]], "n002-work": initial()},
        before_turn=before,
        seed={".gitignore": "not-committed.py\\n"},
    )
    try:
        assert not marker.exists()
        assert not rt.log.query(type="integration_precheck")
        assert root.check_scope is None
    finally:
        rt.log.close()


def test_partial_group_lists_the_missing_observation_before_packaging_without_signing(tmp_path):
    steps = initial()
    steps[-1][0][1]["integration_required"] = {"media": "Exercise the real receiver."}
    rt, root = _run(tmp_path, {"n001-root": [[assign()], [subset(0)], [STOP]], "n002-work": steps})
    try:
        (reply,) = replies(rt)
        assert "FORCHAT_INTEGRATION" in reply and "test_media.py" in reply and "「media」" in reply
        assert "「distribution」" not in reply
        assert not root.check_receipt and not root.check_scope
        assert not rt.log.query(type="integration_precheck")[0].get("scope")
    finally:
        rt.log.close()


@pytest.mark.parametrize("explicit", [True, False])
def test_same_invocation_accumulates_goals_then_runs_again_for_root_and_reviewer(tmp_path, explicit):
    def batch(index):
        call, args = subset(index)
        item = args["check_scope"]["checks"][0]
        item["script"] = "test_both.py"
        if explicit:
            item.update(covers=[item["name"]], name="complete")
        return call, args

    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[assign()], [batch(0)], [batch(1)], [REVIEW], [full_report()]],
            "n002-work": initial(),
            "n003-reviewer": [[("run_checks", {})], [full_report()]],
        },
        seed={
            "test_both.py": "from pathlib import Path\nassert all(Path(p).is_file() for p in ('clip.txt','app.txt'))"
        },
    )
    try:
        assert root.report.verdict == "PASS", replies(rt)
        (partial,) = rt.log.query(type="integration_precheck")
        assert partial["missing"] == ["distribution"]
        for who in (root.id, "n003-reviewer"):
            (check,) = rt.log.query(type="checks_result", worker_id=who)
            (item,) = check["receipt"]["checks"]
            assert check["passed"] and set(item["covers"]) == {"media", "distribution"}
            assert set(check["receipt"]["candidate_files"]) == {"clip.txt", "app.txt"}
    finally:
        rt.log.close()


@pytest.mark.parametrize(
    "changed, when",
    [
        ("dist/app.txt", "before"),
        ("dist/companion.txt", "before"),
        ("dist/app.txt", "after_prepare"),
        ("dist/app.txt", "supplement"),
    ],
)
def test_partial_probe_cannot_run_with_replaced_outputs_even_if_script_would_pass(
    tmp_path, changed, when, monkeypatch
):
    from test_requirement_driven import _write_and_commit

    steps = initial()
    command = ["python", "build.py"]
    outputs = ["dist/app.txt", "dist/companion.txt"]
    steps[0] = _write_and_commit(
        "build fixtures",
        {
            "test_media.py": (
                "from pathlib import Path\nif Path('dist/app.txt').is_file(): "
                "print('CHECKED=' + Path('dist/app.txt').read_text())"
            ),
            "test_distribution.py": "assert True",
            "clip.txt": "v1",
            "app.txt": "ok",
            "build.py": (
                "from pathlib import Path\nPath('dist').mkdir(exist_ok=True)\n"
                f"for p in {outputs!r}: Path(p).write_text('expected')"
            ),
            ".gitignore": "dist/\n",
        },
    )
    steps[2][0][1]["delivery_commands"] = [{"command": command, "outputs": outputs}]
    local = subset(0)
    local[1]["check_scope"]["candidate_files"] = [outputs[0]]
    replaced = []

    def before(_system):
        path = tmp_path / "project" / changed
        if path.exists() and not replaced:
            path.write_text("replacement")
            replaced.append(True)

    from forchat.workflows import runtime_tools

    original = runtime_tools.prepare_partial_check

    def prepare(*args):
        if when == "supplement" and args[0].log.query(type="integration_precheck"):
            before(None)
        bound = original(*args)
        if when == "after_prepare":
            before(None)
        return bound

    monkeypatch.setattr(runtime_tools, "prepare_partial_check", prepare)
    build = ("bash", {"command": command})
    follow = [[subset(1)]] if when == "supplement" else [[build], [local]]
    rt, root = _run(
        tmp_path,
        {"n001-root": [[assign()], [build], [local], *follow, [STOP]], "n002-work": steps},
        before_turn=before if when == "before" else None,
    )
    try:
        first, second = replies(rt)
        if when == "supplement":
            first, second = second, first
        assert replaced and not first.startswith("验收总结果：PASS")
        if when != "after_prepare":
            assert "CHECKED=" not in first and "build.py" in first and changed in first
        assert second.startswith("验收总结果：PASS") and "CHECKED=expected" in second
        accepted = [e for e in rt.log.query(type="integration_precheck") if e.get("scope")]
        assert len(accepted) == 1 and not root.check_scope and not root.check_receipt
    finally:
        rt.log.close()
