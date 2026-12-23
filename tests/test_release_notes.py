"""The delivery policy governs duplicate release facts, not ordinary README edits."""

import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _scope, _write_and_commit

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
END = ("report", {"verdict": "FAIL", "summary": "End here."})
CHECK = ("run_checks", {"check_scope": _scope("docs", "README.md")})
ASSIGN = (
    "dispatch",
    {"children": [{"task": "Write documentation", "acceptance_cases": ["docs"]}], "wait": True},
)
LINK = "Version 1.2.3. Build with npm run build.\nSee [release record](release/RELEASE.md) for SHA-256.\n"
HASH = "ef31" * 16


def test_pure_checksum_update_does_not_wake_the_writer(tmp_path):
    text = "请只改 README.md，把发布包 app.zip 的 SHA-256 更新为 " + HASH + " 并提交。"
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[ASSIGN], [("send", {"worker_id": "n002-work", "message": text})], [END]],
            "n002-work": [
                _write_and_commit("notes", {"README.md": LINK, "test_docs.py": "assert True"}),
                [CHECK],
                [_report("docs")],
            ],
        },
    )
    try:
        assert not rt.log.query(type="worker_followup_requested")
        assert rt.workers["n002-work"].delivery == 1
        (result,) = [
            e["result"]
            for e in rt.log.iter_events("tools")
            if e["type"] == "tool_result" and e["tool"] == "send"
        ]
        assert "未续派" in result and "发布记录" in result
        assert (rt.workspace.root / "README.md").read_text(encoding="utf8") == LINK
        assert root.report.verdict == "FAIL"
    finally:
        rt.log.close()


def test_mixed_edit_still_runs_and_raw_git_commit_cannot_bypass_readme_policy(tmp_path):
    message = (
        "只改 README.md，把发布包 app.zip 的 SHA-256 更新为 "
        + HASH
        + "。\n1) 更新值。\n2) 补一行离线导入的操作方法。"
    )
    revised = LINK + "Offline import uses the file menu.\n"
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [
                [ASSIGN],
                [("send", {"worker_id": "n002-work", "message": message})],
                [("wait", {})],
                [END],
            ],
            "n002-work": [
                _write_and_commit("notes", {"README.md": LINK, "test_docs.py": "assert True"}),
                [CHECK],
                [_report("docs")],
                _write_and_commit(
                    "volatile", {"README.md": revised + "release/app.zip SHA-256 " + HASH + "\\n"}
                ),
                [CHECK],
                [_report("docs")],
                _write_and_commit("link", {"README.md": revised}),
                [CHECK],
                [_report("docs")],
            ],
        },
    )
    try:
        assert root.report.verdict == "FAIL"
        assert len(rt.log.query(type="worker_followup_requested")) == 1
        (issue,) = rt.log.query(type="report_pending", worker_id="n002-work")
        assert "README" in issue["missing"] and "发布记录" in issue["missing"]
        assert (rt.workspace.root / "README.md").read_text(encoding="utf8") == revised
    finally:
        rt.log.close()


def test_existing_measurements_and_stable_instructions_do_not_block_other_edits(tmp_path):
    body = LINK + "To test SHA-256 validation change byte 3500 in the local fixture.\n"
    body += "备份校验示例：将备份第 3500 字节取反，预期 SHA-256 不匹配。\n"
    body += "Installation needs 400 MB of free space. Run Get-FileHash release/app.exe.\n"
    body += "release/app.exe 与 release/app.zip 存在且大于 1 MB，记录实际大小与 SHA-256。\n"
    body += "The installer must be at least 1 MiB. See release/record.json.\n"
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[ASSIGN], [END]],
            "n002-work": [
                _write_and_commit("docs", {"README.md": body, "test_docs.py": "assert True"}),
                [CHECK],
                [_report("docs")],
            ],
        },
        seed={"README.md": "Previous documentation.\n"},
    )
    try:
        assert (rt.workspace.root / "README.md").read_text(encoding="utf8") == body
        assert not rt.log.query(type="report_pending", worker_id="n002-work")
    finally:
        rt.log.close()

@pytest.mark.parametrize("reading", [
    "本次实测 release/app.zip 大于 10 MB",
    "release/app.exe 必须大于 1 MB，实测 64 MB",
    "release/app.exe 不得小于 2 MB，SHA-256 abcd135abc",
    "安装包 > 1 MB，构建提交 6c37fbc",
    "安装包必须大于 1 MB。当前安装包体积 2,100,988 字节。",
])
def test_limits_do_not_mask_observations_or_build_identity(reading):
    from forchat.workflows.delivery.release_notes import _measured_line

    assert _measured_line(reading)
