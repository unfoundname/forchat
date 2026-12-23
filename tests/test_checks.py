"""Deterministic Python checks through the host API and worker tool."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir


def test_python_checks_execute_in_workspace() -> None:
    from forchat.checks import run_python_checks

    work = tmpdir()
    (work / "input.txt").write_text("验收输入", encoding="utf-8")
    script = work / "check.py"
    script.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "print(json.dumps({'input': Path('input.txt').read_text(encoding='utf-8'), "
        "'arg': sys.argv[1]}, ensure_ascii=False))\n",
        encoding="utf-8",
    )

    result = run_python_checks([
        {"name": "real execution", "script": "check.py", "args": ["参数"]},
    ], work, 10)

    assert result["status"] == "pass", result
    check = result["checks"][0]
    assert check["status"] == "pass" and check["returncode"] == 0, check
    assert check["error"] is None and check["stderr"] == "", check
    assert json.loads(check["stdout"]) == {"input": "验收输入", "arg": "参数"}, check


def test_host_can_run_trusted_script_outside_workspace() -> None:
    from forchat.checks import run_python_checks

    work, trusted = tmpdir(), tmpdir()
    (work / "answer.txt").write_text("42", encoding="utf-8")
    script = trusted / "grade.py"
    script.write_text("from pathlib import Path\nprint(Path('answer.txt').read_text())\n",
                      encoding="utf-8")
    checks = [{"name": "host grade", "script": str(script)}]

    denied = run_python_checks(checks, work, 10)
    assert denied["status"] == "fail" and "脚本越界" in denied["checks"][0]["error"], denied
    allowed = run_python_checks(checks, work, 10, trusted_root=trusted)
    assert allowed["status"] == "pass", allowed
    assert allowed["checks"][0]["stdout"].strip() == "42", allowed


def test_run_checks_pass_fail_summary() -> None:
    from forchat import registry, tools  # noqa: F401
    from forchat.isolation import workspace_scope
    from forchat.text import TOOL_RESULT_CONTEXT_CHARS, clip_text

    work = tmpdir()
    (work / "ok.py").write_text("print('x' * 6000)\n", encoding="utf-8")
    (work / "bad.py").write_text(
        "import sys\nprint('检查错误', file=sys.stderr)\nraise SystemExit(3)\n",
        encoding="utf-8",
    )
    with workspace_scope(work):
        out = registry.execute("run_checks", json.dumps({"checks": [
            {"name": "good", "script": "ok.py"},
            {"name": "before", "script": "ok.py"},
            {"name": "bad", "script": "bad.py"},
            {"name": "after", "script": "ok.py"},
        ]}))

    assert out.startswith("验收总结果：FAIL\n"), out
    assert "good: PASS" in out and "bad: FAIL(exit=3)" in out, out
    assert "检查错误" in out, out
    summary = clip_text(out, TOOL_RESULT_CONTEXT_CHARS)
    assert "bad: FAIL(exit=3)" in summary and "after: PASS" in summary


def test_run_checks_journals_the_actual_source_location_before_large_evidence() -> None:
    from types import SimpleNamespace

    from forchat import registry, tools  # noqa: F401
    from forchat.check_evidence import read_check_evidence
    from forchat.isolation import workspace_scope
    from forchat.primitives.store import EventLog
    from forchat.primitives.tool_receipt import record_tool_result
    from forchat.secrets_runtime import secret_scope

    work = tmpdir()
    (work / "src").mkdir()
    source = work / "src/AppRail.tsx"
    candidates = [source, *(work / f"asset-{i:02}.txt" for i in range(50))]
    for path in candidates:
        path.write_text("candidate input", encoding="utf-8")
    secret = "forchat-fixture-not-a-credential"
    diagnostic = f'{source.as_posix()}:86:11: ERROR: Expected ")" but found "{{" token={secret}'
    (work / "build.py").write_text(
        f"print('error during build:')\nprint({diagnostic!r})\nprint('stack' * 1000)\nraise SystemExit(1)\n",
        encoding="utf-8",
    )
    log = EventLog(work / "receipts")
    try:
        with workspace_scope(work), secret_scope({"fixture": secret}):
            result = registry.execute("run_checks", json.dumps({
                "checks": [{"name": "renderer", "script": "build.py"}],
                "candidate_files": [path.relative_to(work).as_posix() for path in candidates],
            }))
            worker = SimpleNamespace(id="reviewer", delivery=2)
            runtime = SimpleNamespace(log=log, _enforce_disk_budget=lambda: None)
            record_tool_result(runtime, worker, "run_checks", result, call_id="build-failure")
    finally:
        log.close()
    hint = 'src/AppRail.tsx:86:11: ERROR: Expected ")" but found "{" token=«redacted»'
    assert result.splitlines()[0] == f"验收总结果：FAIL · exit=1 · {hint}"
    assert read_check_evidence(result)["failed"] == ["renderer"]
    for stream in ("events", "tools"):
        record = next(e for e in EventLog.iter_existing(work / "receipts", stream=stream)
                      if e.get("tool_call_id") == "build-failure")
        assert hint in record["result"] and secret not in record["result"]


def test_run_checks_rejects_prefix_sibling() -> None:
    """A workspace prefix sibling cannot authorize a worker tool's script."""
    import shutil

    from forchat import registry, tools  # noqa: F401
    from forchat.isolation import workspace_scope

    work = tmpdir()
    sibling = work.parent / f"{work.name}-evil"
    sibling.mkdir()
    marker = work / "executed.txt"
    (sibling / "x.py").write_text(
        f"open(r'{marker}', 'w', encoding='utf-8').write('x')\n", encoding="utf-8"
    )
    try:
        with workspace_scope(work):
            out = registry.execute("run_checks", json.dumps({"checks": [
                {"name": "evil", "script": f"../{sibling.name}/x.py"},
            ]}))
    finally:
        shutil.rmtree(sibling, ignore_errors=True)

    assert "脚本越界" in out, out
    assert not marker.exists(), "越界脚本不能被执行"


def test_run_checks_evidence_distinguishes_reference_change_from_same_failure() -> None:
    from forchat import registry, tools  # noqa: F401
    from forchat.check_evidence import read_check_evidence
    from forchat.isolation import workspace_scope

    work = tmpdir()
    (work / "check.py").write_text("print('gap=2')\nraise SystemExit(1)\n", encoding="utf-8")
    reference = work / "reference.txt"
    reference.write_text("reference version 1", encoding="utf-8")
    args = json.dumps({"checks": [{"script": "check.py"}], "baseline_files": ["reference.txt"]})
    with workspace_scope(work):
        first = read_check_evidence(registry.execute("run_checks", args))
        assert first == read_check_evidence(registry.execute("run_checks", args))
        reference.write_text("reference version 2", encoding="utf-8")
        second = read_check_evidence(registry.execute("run_checks", args))
    assert first["result"] == second["result"]
    assert first["baseline"] != second["baseline"]


def test_candidate_changed_during_check_does_not_emit_pass_receipt() -> None:
    from forchat import registry, tools  # noqa: F401
    from forchat.check_evidence import read_check_evidence
    from forchat.isolation import workspace_scope

    work = tmpdir()
    (work / "candidate.txt").write_text("before", encoding="utf-8")
    (work / "check.py").write_text(
        "from pathlib import Path\nPath('candidate.txt').write_text('after', encoding='utf-8')\n",
        encoding="utf-8",
    )
    with workspace_scope(work):
        output = registry.execute("run_checks", json.dumps({
            "checks": [{"script": "check.py"}], "candidate_files": ["candidate.txt"],
        }))
    assert output.startswith("验收总结果：FAIL") and "发生变化" in output
    assert read_check_evidence(output) is None


def test_trusted_scripts_do_not_expand_cwd_or_script_boundary() -> None:
    from forchat.checks import run_python_checks

    work = tmpdir()
    trusted = work.parent / f"{work.name}-trusted"
    sibling = work.parent / f"{work.name}-trusted-evil"
    trusted.mkdir()
    sibling.mkdir()
    for folder in (trusted, sibling):
        (folder / "check.py").write_text("print('executed')\n", encoding="utf-8")

    result = run_python_checks([
        {"name": "cwd escape", "script": str(trusted / "check.py"), "cwd": str(trusted)},
        {"name": "script escape", "script": str(sibling / "check.py")},
    ], work, 10, trusted_root=trusted)

    assert result["status"] == "fail", result
    assert "cwd 越界" in result["checks"][0]["error"], result
    assert "脚本越界" in result["checks"][1]["error"], result
    assert all(row["returncode"] is None and not row["stdout"] for row in result["checks"])


def test_python_checks_distinguish_check_failure_from_timeout() -> None:
    from forchat.checks import run_python_checks

    work = tmpdir()
    (work / "fail.py").write_text(
        "import sys\nprint('诊断', file=sys.stderr)\nraise SystemExit(7)\n", encoding="utf-8"
    )
    (work / "slow.py").write_text("import time\ntime.sleep(10)\n", encoding="utf-8")

    result = run_python_checks([
        {"name": "name: PASS", "script": "fail.py"},
        {"name": "timeout", "script": "slow.py"},
    ], work, 0.5)

    assert result["status"] == "fail", result
    failed, timed_out = result["checks"]
    assert failed["status"] == "fail" and failed["returncode"] == 7, failed
    assert failed["error"] is None and "诊断" in failed["stderr"], failed
    assert timed_out["status"] == "fail" and timed_out["returncode"] is None, timed_out
    assert "超时" in timed_out["error"], timed_out


def test_python_checks_report_execution_errors() -> None:
    from forchat.checks import run_python_checks

    work = tmpdir()
    (work / "ok.py").write_text("print('ok')\n", encoding="utf-8")
    result = run_python_checks([
        {"script": "ok.py", "cwd": "missing-directory"},
        {"script": "missing.py"},
        {"script": "ok.txt"},
    ], work, 10)

    assert result["status"] == "fail", result
    assert all(row["error"] and row["returncode"] is None for row in result["checks"]), result


def test_python_checks_reject_string_args() -> None:
    from forchat.checks import run_python_checks

    work = tmpdir()
    (work / "ok.py").write_text("print('executed')\n", encoding="utf-8")
    result = run_python_checks([{"script": "ok.py", "args": "abc"}], work, 10)

    assert result["status"] == "fail", result
    assert "args" in result["checks"][0]["error"], result
    assert not result["checks"][0]["stdout"], result


def main() -> int:
    return run("确定性验收执行器", [
        ("真实执行、工作目录与 UTF-8", test_python_checks_execute_in_workspace),
        ("host 可信检查脚本", test_host_can_run_trusted_script_outside_workspace),
        ("worker PASS/FAIL 与 stderr", test_run_checks_pass_fail_summary),
        ("worker 构建失败保留精确定位", test_run_checks_journals_the_actual_source_location_before_large_evidence),
        ("worker 拒绝前缀绕过", test_run_checks_rejects_prefix_sibling),
        ("可信脚本仍限制 cwd 与脚本根", test_trusted_scripts_do_not_expand_cwd_or_script_boundary),
        ("检查失败与超时分开", test_python_checks_distinguish_check_failure_from_timeout),
        ("无法执行检查", test_python_checks_report_execution_errors),
        ("args 必须是参数数组", test_python_checks_reject_string_args),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
