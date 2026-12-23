import hashlib
import json
from types import SimpleNamespace

import pytest

from forchat.frontend_contract_suite import (
    run_contracts,
    select_contracts,
    validate_vitest_page_scopes,
)


def test_page_vitest_runs_only_the_frozen_owned_files_and_preserves_the_integration_inventory():
    favorites = {"files": ["favorites.test.ts"], "names": ["favorites error state"]}
    history = {"files": ["history.test.ts"], "names": ["history filter"]}
    suite = {"config": "vitest.config.ts", "files": [*favorites["files"], *history["files"]],
             "names": [*favorites["names"], *history["names"]],
             "file_hashes": {"favorites.test.ts": "a" * 64, "history.test.ts": "b" * 64},
             "page_scopes": {"owner:page-favorites": favorites, "owner:page-history": history}}
    plan = {"vitest": suite, "python_checks": [{"id": "integration"}]}
    validate_vitest_page_scopes(suite)
    scoped = select_contracts(plan, "owner:page-favorites", coverage="page_scope", probe_only=False)
    assert scoped == {"vitest": {"config": "vitest.config.ts", **favorites,
                                 "file_hashes": {"favorites.test.ts": "a" * 64}}}
    assert select_contracts(plan, "owner:page-settings", coverage="page_scope", probe_only=False) == {}
    assert select_contracts(plan, "owner:page-favorites", coverage="supplemental", probe_only=True) == {}
    assert select_contracts(plan, None, coverage="declared_suite", probe_only=False) is plan


@pytest.mark.parametrize("scope", [
    {"files": ["../private.test.ts"], "names": ["history filter"]},
    {"files": ["history.test.ts"], "names": ["unlisted"]},
    {"files": ["history.test.ts"], "names": []},
    {"files": ["favorites.test.ts"], "names": ["history filter"]},
])
def test_page_vitest_rejects_unfrozen_and_overlapping_assignments(scope):
    suite = {"config": "vitest.config.ts", "files": ["favorites.test.ts", "history.test.ts"],
             "names": ["favorites error state", "history filter"],
             "page_scopes": {"owner:page-favorites": {"files": ["favorites.test.ts"], "names": ["favorites error state"]},
                             "owner:page-history": scope}}
    with pytest.raises(ValueError, match="vitest.page_scopes"):
        validate_vitest_page_scopes(suite)


@pytest.mark.parametrize("name,state,expected", [
    ("original","passed",True), ("renamed","passed",False),
    ("original","skipped",False), ("original","failed",False),
])
def test_signed_vitest_inventory(tmp_path,monkeypatch,name,state,expected):
    def invoke(*args):
        result={"success":True,"testResults":[{"assertionResults":[{"fullName":name,"status":state}]}]}
        (tmp_path/".forchat-vitest.json").write_text(json.dumps(result))
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr("forchat.frontend_contract_suite.subproc.run",invoke)
    rows=[]
    run_contracts(tmp_path,"node","node_modules",{"vitest":{"config":"web.ts","names":["original"]}},tmp_path,rows)
    assert rows[0]["passed"] is expected


@pytest.mark.parametrize("pinned,assertions,expected", [
    (True, [("original", "passed"), ("new regression", "passed")], True),
    (True, [("original", "passed"), ("new regression", "failed")], False),
    (True, [("new regression", "passed")], False),
    (True, [("original", "passed"), ("original", "passed")], False),
    (False, [("original", "passed"), ("new regression", "passed")], False),
])
def test_vitest_allows_additional_passing_tests_in_pinned_files(tmp_path, monkeypatch, pinned, assertions, expected):
    target = tmp_path / "chat.test.ts"
    target.touch()

    def invoke(*args):
        cases = [{"fullName": name, "status": status} for name, status in assertions]
        result = {"success": True, "testResults": [{"name": target.as_posix(), "assertionResults": cases}]}
        (tmp_path / ".forchat-vitest.json").write_text(json.dumps(result), encoding="utf8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("forchat.frontend_contract_suite.subproc.run", invoke)
    suite = {"config": "vite.config.ts", "names": ["original"]}
    if pinned:
        suite["files"] = [target.name]
    rows = []
    run_contracts(tmp_path, "node", "node_modules", {"vitest": suite}, tmp_path, rows)
    assert rows[0]["passed"] is expected
    if expected:
        assert rows[0]["actual"] == "1/1；附加用例 1/1；"


def test_ipc_requires_the_actual_probe_and_every_declared_receipt(tmp_path,monkeypatch):
    probe = tmp_path / "probe.cjs"
    probe.write_text("/* fixture */", encoding="utf8")
    plan={"ipc_probe":{"script":probe.name,"sha256":hashlib.sha256(probe.read_bytes()).hexdigest(),
                       "names":["invoke","unsubscribe"]}}
    monkeypatch.setattr("forchat.frontend_contract_suite.subproc.run",lambda *a: SimpleNamespace(
        returncode=0,stdout='{"ipc_case":"invoke","passed":true}\n',stderr=""))
    rows=[]
    run_contracts(tmp_path,"node","node_modules",plan,tmp_path,rows)
    assert rows[0]["passed"] is False
    probe.write_text("/* changed */")
    rows=[]
    run_contracts(tmp_path,"node","node_modules",plan,tmp_path,rows)
    assert "冻结" in rows[0]["actual"]


def test_frozen_python_check_is_delegated_to_shared_check_runner(tmp_path, monkeypatch):
    design = tmp_path / "design.py"
    design.write_bytes(b"print('validated design')\n")
    calls = []

    def run(checks, workspace, timeout):
        calls.append((checks, workspace, timeout))
        return {"checks":[{"status":"pass", "returncode":0, "stdout":"validated design", "stderr":""}]}

    monkeypatch.setattr("forchat.checks.run_python_checks", run)
    plan = {"python_checks":[{"id":"design-system","script":design.name,
                              "sha256":hashlib.sha256(design.read_bytes()).hexdigest(),"timeout_seconds":17}]}
    rows = []
    run_contracts(tmp_path, "node", "node_modules", plan, tmp_path, rows)
    assert [(r["id"],r["passed"]) for r in rows] == [("design-system",True)]
    assert len(calls)==1 and calls[0][1:]==(tmp_path,17)
    design.write_bytes(b"print('changed')\n")
    rows = []
    run_contracts(tmp_path, "node", "node_modules", plan, tmp_path, rows)
    assert [(r["id"],r["passed"]) for r in rows] == [("design-system",False)]
    assert len(calls)==1


def test_renderer_vitest_targets_and_returned_files_must_match(tmp_path, monkeypatch):
    target = tmp_path / "src/renderer/voice.test.ts"
    target.parent.mkdir(parents=True)
    target.touch()
    name = "renderer voice plays"
    files = ["src/renderer/voice.test.ts"]
    observed = [target]

    def run(argv, cwd, timeout):
        assert argv[-len(files):] == files
        data = {"success":True,"testResults":[{"name":path.as_posix(),
                "assertionResults":[{"fullName":name,"status":"passed"}]} for path in observed]}
        (tmp_path / ".forchat-vitest.json").write_text(json.dumps(data))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("forchat.frontend_contract_suite.subproc.run", run)
    plan = {"vitest":{"config":"vitest.config.ts","names":[name],"files":files}}
    rows = []
    run_contracts(tmp_path, "node", "node_modules", plan, tmp_path, rows)
    assert rows[0]["passed"] and rows[0]["files_match"]
    (tmp_path / ".forchat-vitest.json").unlink()
    observed[:] = [tmp_path / "tests/node/not-renderer.test.ts"]
    rows = []
    run_contracts(tmp_path, "node", "node_modules", plan, tmp_path, rows)
    assert not rows[0]["passed"] and not rows[0]["files_match"]


def test_frozen_vitest_hash_rejects_a_rewritten_test_with_the_same_name(tmp_path, monkeypatch):
    target = tmp_path / "favorites.test.ts"
    target.write_bytes(b"expect(result.error).toBeVisible()\n")
    plan = {"vitest": {"config": "vitest.config.ts", "names": ["favorites request fails visibly"],
                       "files": [target.name],
                       "file_hashes": {target.name: hashlib.sha256(target.read_bytes()).hexdigest()}}}
    calls = []

    def run(*args):
        calls.append(args)
        data = {"success": True, "testResults": [{"name": target.as_posix(), "assertionResults": [
            {"fullName": "favorites request fails visibly", "status": "passed"}]}]}
        (tmp_path / ".forchat-vitest.json").write_text(json.dumps(data), encoding="utf8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("forchat.frontend_contract_suite.subproc.run", run)
    rows = []
    run_contracts(tmp_path, "node", "node_modules", plan, tmp_path, rows)
    assert rows[0]["passed"] and len(calls) == 1
    (tmp_path / ".forchat-vitest.json").unlink()
    target.write_bytes(b"expect(true).toBe(true)\n")
    rows = []
    run_contracts(tmp_path, "node", "node_modules", plan, tmp_path, rows)
    assert len(calls) == 1 and not rows[0]["passed"]
    assert target.name in rows[0]["actual"] and "冻结哈希" in rows[0]["actual"]
