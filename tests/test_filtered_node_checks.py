"""Name filtering must not accidentally turn an empty Node run into a pass."""
import shutil

import pytest
from test_node_check_entries import _fixture, _prepare

from forchat.checks import run_python_checks


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_name_pattern_runs_a_real_subset_and_never_signs_an_empty_match(tmp_path):
    _fixture(tmp_path)
    test_file = tmp_path / "tests/docs-readme.test.mjs"
    test_file.write_text("import test from 'node:test'; test('README installs',()=>{});"
                         "test('other',()=>{throw new Error('unexpected suite')})")
    selected = _prepare(tmp_path, [{"script":"node --test --test-name-pattern=^README tests/docs-readme.test.mjs"}])
    assert "tests/docs-readme.test.mjs" in selected["baseline_files"]
    passed = run_python_checks(selected["checks"], tmp_path, 20)
    assert passed["status"] == "pass" and "README installs" in passed["checks"][0]["stdout"]
    nothing = _prepare(tmp_path, [{"script":"node --test --test-name-pattern=^missing tests/docs-readme.test.mjs"}])
    empty = run_python_checks(nothing["checks"], tmp_path, 20)
    assert empty["status"] == "fail" and empty["checks"][0]["returncode"] == 0
    assert "未匹配" in empty["checks"][0]["error"]


@pytest.mark.parametrize("flag", ["--test-name-pattern=", "--test-reporter=./code.js", "--watch"])
def test_unbounded_or_executable_options_do_not_become_check_inputs(tmp_path, flag):
    _fixture(tmp_path)
    with pytest.raises(ValueError):
        _prepare(tmp_path, [{"script":"node","args":["--test",flag,"tests/a.test.ts"]}])


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
@pytest.mark.parametrize("entry", [
    {"script":"node --test --test-isolation=none tests/one.test.mjs"},
    {"script":"node", "args":["--test","--test-isolation=none","tests/one.test.mjs"]},
    {"script":"node", "args":["--test-isolation=none","tests/one.test.mjs"]},
])
def test_explicit_node_isolation_keeps_the_original_argv_and_evidence(tmp_path, entry):
    _fixture(tmp_path)
    (tmp_path/"tests/one.test.mjs").write_text(
        'import test from "node:test";test("isolation-fixture",()=>{});', encoding="utf8")
    scope = _prepare(tmp_path, [entry])
    assert "tests/one.test.mjs" in scope["baseline_files"]
    expected = [*entry["script"].split(), *entry.get("args", [])]
    assert scope["checks"][0]["args"] == expected
    result = run_python_checks(scope["checks"], tmp_path, 20)
    assert result["status"] == "pass" and "isolation-fixture" in result["checks"][0]["stdout"]


def test_user_requested_typescript_build_keeps_emit_and_is_not_an_automatic_probe(tmp_path):
    from forchat.check_specs import prepare_check_scope
    from forchat.node_check_entries import compiler_probe_config

    _fixture(tmp_path)
    name = "tsconfig.electron.json"
    (tmp_path/name).write_text("{}", encoding="utf8")
    scope = _prepare(tmp_path, [{"script": "tsc -p " + name}])
    entry = scope["checks"][0]
    assert entry["args"] == ["tsc", "-p", name]
    assert name in scope["baseline_files"] and prepare_check_scope(scope, tmp_path) == scope
    assert compiler_probe_config(tmp_path, entry["script"], entry["args"]) is None
