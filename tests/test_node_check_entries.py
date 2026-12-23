"""Local checks must track project inputs, not packages installed in node_modules."""
import json
import shutil

import pytest

from forchat import check_specs
from forchat.check_evidence import check_baseline
from forchat.checks import run_python_checks
from forchat.policy import Policy


def _fixture(workdir):
    (workdir / "tests").mkdir(parents=True)
    (workdir / "package.json").write_text(json.dumps({
        "scripts":{"test":"node run.mjs"}, "devDependencies":{"vitest":"1.0.0"},
    }))
    (workdir / "package-lock.json").write_text("{}")
    (workdir / "run.mjs").write_text("console.log('ran local suite')")
    (workdir / "tests/a.test.ts").write_text("import {test} from 'vitest';")
    (workdir / "tests/b.test.ts").write_text("import {test} from 'vitest';")
    (workdir / "tsconfig.node.json").write_text("{}")
    for exe in ("vitest/vitest.mjs", "typescript/bin/tsc"):
        cli = workdir / "node_modules" / exe
        cli.parent.mkdir(parents=True)
        cli.write_text("console.log(JSON.stringify(process.argv.slice(2)));")


def _prepare(workdir, specs):
    test = "tests/a.test.ts" if (workdir/"tests/a.test.ts").exists() else "sub/run.mjs"
    scope = {"checks":specs, "candidate_files":[test]}
    result = check_specs.prepare_check_scope(scope, workdir)
    assert not check_specs.check_scope_problem(result)
    assert not Policy(workdir).check("run_checks",json.dumps(result))
    return result


def test_absolute_check_directory_must_resolve_inside_this_checkout(tmp_path):
    from forchat.check_specs import prepare_check_scope
    tree = tmp_path/"checkout"
    tree.mkdir()
    (tree/"probe.mjs").write_text("process.exit(0)")
    data = {"checks":[{"script":"probe.mjs","cwd":str(tree)}],"candidate_files":["probe.mjs"]}
    assert prepare_check_scope(data,tree)["checks"][0]["cwd"]=="."
    for cwd in (str(tmp_path), "..", "../peer"):
        data["checks"][0]["cwd"]=cwd
        with pytest.raises(ValueError,match="cwd"):
            prepare_check_scope(data,tree)


def test_candidate_error_points_at_the_directory_and_missing_path_before_launch(tmp_path):
    from forchat.isolation import workspace_scope
    from forchat.tools.run_checks import run_checks
    _fixture(tmp_path)
    with workspace_scope(tmp_path):
        issue = run_checks([{"script":"run.mjs"}], candidate_files=["run.mjs","tests","missing.js"])
    assert issue.startswith("错误") and "tests" in issue and "目录" in issue
    assert "missing.js" in issue and "run.mjs" not in issue


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_node_test_flag_tracks_each_explicit_input_and_concurrency(tmp_path):
    _fixture(tmp_path)
    for filename in ("tests/one.test.mjs","tests/two.test.mjs"):
        (tmp_path/filename).write_text('import test from "node:test"; test("real",()=>{});')
    scope = _prepare(tmp_path, [{"script":"node","args":["--test","--test-concurrency=1",
                                 "tests/one.test.mjs","tests/two.test.mjs"]},
                                {"script":"node --test tests/one.test.mjs"}])
    assert set(scope["baseline_files"]) >= {"tests/one.test.mjs","tests/two.test.mjs"}
    assert scope==check_specs.prepare_check_scope(scope,tmp_path)
    result = run_python_checks(scope["checks"],tmp_path,20)
    assert result["status"]=="pass" and len(result["checks"])==2
    assert all("real" in row["stdout"] for row in result["checks"])


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_node_check_tracks_one_script_without_executing_its_body(tmp_path):
    _fixture(tmp_path)
    project = tmp_path / "local"
    project.mkdir()
    entry = project / "release cli.mjs"
    entry.write_text("throw new Error('never execute this script')", encoding="utf8")
    items = [{"script": "node", "args": ["--check", entry.name]},
             {"script": 'node --check "release cli.mjs"'}, {"script": "node", "args": ["-c", entry.name]}]
    for item in items:
        scope = check_specs.prepare_check_scope({"checks": [dict(item, cwd="local")]}, tmp_path, local=True)
        check, = scope["checks"]
        assert check["script"] == "local/release cli.mjs"
        assert check["args"] == ["node", "--check", entry.name]
        assert check["script"] in scope["baseline_files"]
        assert check_specs.prepare_check_scope(scope, tmp_path, local=True) == scope
        assert run_python_checks([check], tmp_path, 20)["status"] == "pass"
    entry.write_text("const broken =", encoding="utf8")
    failed = run_python_checks([check], tmp_path, 20)
    assert failed["status"] == "fail" and "SyntaxError" in failed["checks"][0]["stderr"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_deep_worker_can_run_a_checked_probe_at_the_windows_path_limit(tmp_path):
    from pathlib import Path

    from forchat.atomic_file import native_path
    relative = ".evidence/" + "path-in-private-worktree/"*10 + "verify-static.mjs"
    entry=Path(native_path(tmp_path/relative))
    entry.parent.mkdir(parents=True)
    entry.write_text("console.log('verified')")
    result = run_python_checks([{"script":relative}],tmp_path,15)
    assert result["status"]=="pass" and "verified" in result["checks"][0]["stdout"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_interpreter_arguments_resolve_to_the_same_versioned_scripts(tmp_path):
    _fixture(tmp_path)
    folder = tmp_path / "local scripts"
    folder.mkdir()
    (folder/"entry.mjs").write_text("console.log(process.argv[2])")
    (folder/"review.py").write_text("import sys\nprint(sys.argv[1])")
    scope = _prepare(tmp_path, [
        {"script":"node", "args":["local scripts/entry.mjs","input value"]},
        {"script":'node "local scripts/entry.mjs" "input value"'},
        {"script":"python", "args":["local scripts/review.py","input value"]},
    ])
    entries = scope["checks"]
    assert entries[0] == entries[1]
    assert [check["script"] for check in entries] == ["local scripts/entry.mjs"]*2+["local scripts/review.py"]
    assert scope == check_specs.prepare_check_scope(scope, tmp_path)
    result = run_python_checks(entries, tmp_path, 20)
    assert [e["stdout"].strip() for e in result["checks"]] == ["input value"]*3


@pytest.mark.parametrize("entry", [
    {"script": "node --check ../other.mjs"},
    {"script": "node", "args": ["--check", "run.mjs", "other.js"]},
    {"script": "node --check --import run.mjs"},
    {"script": "node --check node_modules/vitest/vitest.mjs"},
    {"script":"node","args":["--test","--import","bad.mjs"]},
    {"script":"node --test ../external.mjs"},
    {"script":"node","args":["--test","--test-concurrency=0","a.test.mjs"]},
    {"script":"node", "args":["-e","console.log(1)"]},
    {"script":"node ../out.mjs"},
    {"script":"node run.mjs && echo injected"},
    {"script":"python -c print(1)"},
    {"script":"node", "args":["node_modules/unsafe/runner.mjs"]},
])
def test_interpreter_form_never_runs_inline_code_or_leaves_the_checkout(tmp_path, entry):
    _fixture(tmp_path)
    with pytest.raises(ValueError):
        check_specs.prepare_check_scope({"checks":[entry],"candidate_files":["run.mjs"]},tmp_path)


@pytest.mark.parametrize("request_text", [
    "npx tsc --noEmit", "tsc --noEmit --project tsconfig.json", "tsc -p tsconfig.json --noEmit",
])
def test_typecheck_resolves_package_config_without_walking_above_the_worktree(tmp_path, request_text):
    _fixture(tmp_path)
    (tmp_path / "tsconfig.json").write_text("{}")
    spec = _prepare(tmp_path, [{"script": request_text}])
    assert spec["checks"][0]["args"] == ["tsc", "--noEmit", "-p", "tsconfig.json"]
    assert "tsconfig.json" in spec["baseline_files"]
    assert check_specs.prepare_check_scope(spec, tmp_path) == spec
    (tmp_path / "tsconfig.json").unlink()
    assert check_specs.resolve_check(tmp_path, spec["checks"][0])[-1]


@pytest.mark.skipif(not shutil.which("npm") or not shutil.which("node"), reason="Node and npm needed")
def test_common_project_checks_bind_the_named_script_directory_and_type_inputs(tmp_path):
    _fixture(tmp_path)
    manifest = tmp_path / "package.json"
    manifest.write_text(json.dumps({"scripts": {"test": "node run.mjs", "typecheck": "node run.mjs",
                                               "build": "node run.mjs"}, "devDependencies": {"vitest": "1"}}))
    (tmp_path / "config.ts").write_text("export default {}")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/form.tsx").write_text("export const Form = 1")
    suite = _prepare(tmp_path, [
        {"name": "types", "script": "npm", "args": ["run", "typecheck"]},
        {"name": "build", "script": "npm run build"},
        {"name": "compiler", "script": "npx tsc --noEmit -p tsconfig.node.json"},
        {"name": "checks", "script": "npx", "args": ["vitest", "run", "tests", "--reporter=basic"]},
        {"name": "config", "script": "vitest", "args": ["run", "--config", "config.ts"]},
        {"name": "folder", "script": "tests"},
        {"name": "file", "script": "tsc", "args": ["--noEmit", "--jsx", "react-jsx",
                                                     "--strict", "--skipLibCheck", "src/form.tsx"]},
        {"name": "manifest", "script": "package.json", "args": ["run", "test", "--", "tests"]},
    ])
    assert all(check["script"] == "package.json" for check in suite["checks"])
    assert {"tests/a.test.ts", "tests/b.test.ts", "tsconfig.node.json", "config.ts",
            "src/form.tsx", "package-lock.json"} <= set(suite["baseline_files"])
    result = run_python_checks(suite["checks"], tmp_path, 20)
    assert result["status"] == "pass", result
    assert all("ran local suite" in result["checks"][i]["stdout"] for i in (0, 1, 7))
    assert json.loads(result["checks"][2]["stdout"]) == ["--noEmit", "-p", "tsconfig.node.json"]
    assert json.loads(result["checks"][3]["stdout"]) == [
        "run", "tests/a.test.ts", "tests/b.test.ts", "--reporter=basic"]
    assert json.loads(result["checks"][4]["stdout"]) == ["run", "--config", "config.ts"]
    assert json.loads(result["checks"][5]["stdout"]) == ["run", "tests/a.test.ts", "tests/b.test.ts"]
    manifest.write_text("{}")
    missing = run_python_checks(suite["checks"][:1], tmp_path, 20)
    assert missing["status"] == "fail" and missing["checks"][0]["returncode"] is None


@pytest.mark.parametrize("entry", [
    {"script": "npx tsc --noEmit -p ../wrong.json"},
    {"script": "vitest run --config ../other/config.ts"},
    {"script": "npm run typecheck && echo bad"},
    {"script": "npm", "args": ["run", "typecheck", "--prefix", "../outside"]},
    {"script": "tests", "args": ["--watch"]},
    {"script": "npx", "args": ["not-installed", "build"]},
    {"script": "tsc", "args": ["--noEmit", "--outDir", "dist", "tests/a.test.ts"]},
])
def test_bad_suite_reports_the_item_without_turning_checks_into_an_inline_shell(tmp_path, entry):
    _fixture(tmp_path)
    with pytest.raises(ValueError, match="bad-item"):
        check_specs.prepare_check_scope({"checks": [{"script": "run.mjs"}, {"name": "bad-item", **entry}]}, tmp_path)


def test_windows_test_filters_are_normalized_before_baseline_selection(tmp_path):
    _fixture(tmp_path)
    suite = _prepare(tmp_path, [
        {"script":r"node_modules\vitest\vitest.mjs", "args":["run", r"tests\a.test.ts"]},
        {"script":"tsc", "args":["--noEmit","-p",r".\tsconfig.node.json"]},
    ])
    assert "tests/a.test.ts" in suite["baseline_files"]
    assert suite["checks"][0]["args"]==["vitest","run","tests/a.test.ts"]
    assert suite["checks"][1]["args"]==["tsc","--noEmit","-p","tsconfig.node.json"]
    with pytest.raises(ValueError):
        _prepare(tmp_path,[{"script":"vitest", "args":["run", r"..\foreign.test.ts"]}])


@pytest.mark.skipif(not shutil.which("node"), reason="node needed")
def test_normalizes_installed_runners_binds_sources_and_propagates_exit_code(tmp_path):
    _fixture(tmp_path)
    suite = _prepare(tmp_path, [
        {"name":"first","script":"node_modules/vitest/vitest.mjs",
         "args":["run","tests/a.test.ts","tests/b.test.ts"]},
        {"name":"second","script":"npx vitest run tests/b.test.ts"},
        {"name":"types","script":"node_modules/typescript/bin/tsc",
         "args":["--noEmit","-p","tsconfig.node.json"]},
    ])
    assert "node_modules" not in json.dumps(suite)
    assert {"package-lock.json", "tests/b.test.ts", "tsconfig.node.json"} <= set(suite["baseline_files"])
    result = run_python_checks(suite["checks"],tmp_path,20)
    assert result["status"]=="pass", result
    assert [json.loads(v["stdout"]) for v in result["checks"]] == [
        ["run","tests/a.test.ts","tests/b.test.ts"], ["run","tests/b.test.ts"],
        ["--noEmit","-p","tsconfig.node.json"]]
    def baseline():
        return check_baseline(tmp_path, suite["checks"], suite["baseline_files"], 20)
    old = baseline()
    (tmp_path/"tests/b.test.ts").write_text("changed")
    assert old and baseline()!=old
    (tmp_path/"node_modules/vitest/vitest.mjs").write_text("process.exit(7)")
    result = run_python_checks(suite["checks"][:1], tmp_path,20)
    assert result["status"]=="fail" and result["checks"][0]["returncode"]==7


@pytest.mark.skipif(not shutil.which("node"), reason="node needed")
def test_direct_vitest_uses_local_runner_not_tsx_and_never_downloads(tmp_path):
    _fixture(tmp_path)
    spec = [{"script":"tests/a.test.ts"}]
    result = run_python_checks(spec,tmp_path,20)
    assert result["status"]=="pass", result
    assert "run" in result["checks"][0]["stdout"]
    (tmp_path/"node_modules/vitest/vitest.mjs").unlink()
    missing = run_python_checks(spec,tmp_path,20)
    assert missing["status"]=="fail" and "vitest" in str(missing["checks"][0]["error"]).lower()


@pytest.mark.skipif(not shutil.which("npm"), reason="npm needed")
def test_subpackage_test_entry_and_cwd_are_bound_to_this_worktree(tmp_path):
    _fixture(tmp_path/"sub")
    scope = _prepare(tmp_path, [{"script":"npm","args":["test"],"cwd":"sub"},
                                {"script":"run.mjs","cwd":"sub"}])
    assert [s["script"] for s in scope["checks"]]==["sub/package.json","sub/run.mjs"]
    result = run_python_checks(scope["checks"],tmp_path,25)
    assert result["status"]=="pass" and all("ran local suite" in r["stdout"] for r in result["checks"])


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed")
def test_workspace_uses_own_runner_and_tracks_the_workspace_lock_without_crossing_a_git_checkout(tmp_path):
    _fixture(tmp_path)
    tree = tmp_path / "separate"
    work = tree / "packages" / "client"
    work.mkdir(parents=True)
    (tree / ".git").write_text("gitdir: declared-checkout")
    (tree / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'")
    (tree / "pnpm-workspace.yaml").write_text("packages: ['packages/*']")
    (work / "entry.test.ts").write_text("import { test } from 'vitest'")
    (work / "package.json").write_text('{"scripts":{"test":"vitest run"}}')
    invocation = {"script": "npx", "args": ["vitest", "run", "entry.test.ts"], "cwd": "separate/packages/client"}
    suite = _prepare(tmp_path, [invocation])
    assert {"separate/pnpm-lock.yaml", "separate/pnpm-workspace.yaml"} <= set(suite["baseline_files"])
    assert "package-lock.json" not in suite["baseline_files"]
    assert run_python_checks(suite["checks"], tmp_path, 10)["status"] == "fail"
    runner = tree / "node_modules" / "vitest" / "vitest.mjs"
    runner.parent.mkdir(parents=True)
    runner.write_text("console.log('from this worktree')")
    result = run_python_checks(suite["checks"], tmp_path, 10)
    assert result["status"] == "pass" and "from this worktree" in result["checks"][0]["stdout"]


def test_versioned_npm_script_and_own_files_are_bound_to_the_verification(tmp_path):
    from types import SimpleNamespace

    from forchat.workflows.delivery.delivery_commands import DeliveryPlan
    _fixture(tmp_path)
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"typecheck": "tsc --noEmit -p tsconfig.node.json",
                    "verify:product": "node run.mjs"}}))
    scope = _prepare(tmp_path, [{"script": "npm run typecheck"}, {"script": "npm run verify:product"}])
    assert {"tsconfig.node.json", "run.mjs"} <= set(scope["baseline_files"])
    plan = DeliveryPlan(checkable=(("npm", "run", "typecheck"),))
    assert plan.covered_by(SimpleNamespace(check_scope=scope), {}, tmp_path)
    other = DeliveryPlan(checkable=(("npm", "run", "something-else"),))
    assert not other.covered_by(SimpleNamespace(check_scope=scope), {}, tmp_path)


@pytest.mark.parametrize("args", [
    ["run","other"], ["test","--","--write"], ["vitest","run","../x.ts"],
    ["vitest","run","--config"], ["vitest","run",".worktrees/another/test.ts"],
    ["tsc","--noEmit","-p","../tsconfig.json"], ["tsc","-p","file.json"],
])
def test_manifest_never_turns_into_a_second_shell_or_cross_tree_entry(tmp_path,args):
    _fixture(tmp_path)
    spec = [{"script":"package.json","args":args}]
    assert check_specs.check_scope_problem({"checks":spec,"candidate_files":["run.mjs"]})
    result=run_python_checks(spec,tmp_path,5)
    assert result["status"]=="fail" and result["checks"][0]["returncode"] is None


@pytest.mark.skipif(not (shutil.which("git") and shutil.which("npm")), reason="Git and npm needed")
def test_nested_package_runner_can_be_replayed_from_committed_inputs(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit
    check = {"checks":[{"name":"sample","script":"npm","args":["test"],"cwd":"library"}],
             "candidate_files":["library/run.mjs"]}
    result = _report("sample")
    rt,root = _run(tmp_path,{
        "n001-root":[[("dispatch",{"children":[{"task":"verify","acceptance_cases":["sample"]}],"wait":True})],
                     [("run_checks",{"check_scope":check})],
                     [("dispatch",{"children":[{"task":"verify","template":"reviewer"}],"wait":True})],
                     [result]],
        "n002-work":[_write_and_commit("package",{
            "library/run.mjs":"console.log('verified')",
            "library/package.json":'{"scripts":{"test":"node run.mjs"}}',
            "library/package-lock.json":'{"lockfileVersion":3}'}),
            [("run_checks",check)], [result]],
        "n003-reviewer":[[("run_checks",{})],[result]]})
    try:
        assert root.report.verdict == "PASS"
        for worker in rt.workers.values():
            assert worker.check_receipt.checks[0]["script"].endswith("library/package.json")
        (rt.workspace.root/"library/package-lock.json").write_text("{}")
        assert not root.check_receipt.current()
    finally:
        rt.log.close()


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed")
def test_installed_checks_run_even_if_the_slice_has_no_manifest(tmp_path):
    _fixture(tmp_path)
    (tmp_path/"package.json").unlink()
    raw = [{"script": "vitest", "args": ["run", "tests/a.test.ts"]},
           {"script": "npx vitest run --reporter=verbose"},
           {"script": "tsc", "args": ["--noEmit", "-p", "tsconfig.node.json"]},
           {"script": "node", "args": ["node_modules/typescript/bin/tsc", "--noEmit", "--types", "node",
                                         "--forceConsistentCasingInFileNames", "--allowImportingTsExtensions",
                                         "tests/b.test.ts"]},
           {"script": "vitest run", "args": ["tests/b.test.ts"]}]
    suite = _prepare(tmp_path, raw)
    assert all(item["script"] != "package.json" for item in suite["checks"])
    assert check_specs.prepare_check_scope(suite, tmp_path) == suite
    result = run_python_checks(suite["checks"], tmp_path, 20)
    assert result["status"] == "pass", result
    executed = [json.loads(row["stdout"]) for row in result["checks"]]
    assert executed[0] == ["run", "tests/a.test.ts"]
    assert "--reporter=verbose" in executed[1]
    assert executed[2] == ["--noEmit", "-p", "tsconfig.node.json"]
    assert executed[3] == raw[3]["args"][1:]
    assert executed[4] == ["run", "tests/b.test.ts"]
    (tmp_path/"tsconfig.node.json").unlink()
    assert check_specs.resolve_check(tmp_path, suite["checks"][2])[-1]


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed")
def test_indirect_vitest_wrapper_uses_its_installed_runner(tmp_path):
    _fixture(tmp_path)
    (tmp_path/"tests/a.test.ts").write_text("// @vitest-environment jsdom\nimport './suite.spec.tsx';")
    (tmp_path/"tests/suite.spec.tsx").write_text("import {it} from 'vitest';")
    res = run_python_checks([{"script": "tests/a.test.ts"}], tmp_path, 20)
    assert res["status"] == "pass", res
    assert json.loads(res["checks"][0]["stdout"]) == ["run", "tests/a.test.ts"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed")
def test_slice_can_use_a_specific_installed_runner_in_private_evidence(tmp_path):
    _fixture(tmp_path)
    tree = tmp_path / ".evidence/harness"
    tree.mkdir(parents=True)
    (tmp_path / "node_modules").rename(tree / "node_modules")
    config = tree / "vite.config.mjs"
    config.write_text("export default {}")
    vite = tree / "node_modules/vite/bin/vite.js"
    vite.parent.mkdir(parents=True)
    vite.write_text("console.log('local build')")
    _checks = [
        {"script": "node .evidence/harness/node_modules/vitest/vitest.mjs", "args": ["run", "tests/a.test.ts"]},
        {"script": "node", "args": [".evidence/harness/node_modules/typescript/bin/tsc",
                                   "--noEmit", "-p", "tsconfig.node.json"]},
        {"script": "node", "args": [".evidence/harness/node_modules/vite/bin/vite.js",
                                   "build", "--config", ".evidence/harness/vite.config.mjs"]},
    ]
    suite = _prepare(tmp_path, _checks)
    assert check_specs.prepare_check_scope(suite, tmp_path) == suite
    assert {"tests/a.test.ts", "tsconfig.node.json", ".evidence/harness/vite.config.mjs"} <= set(suite["baseline_files"])
    result = run_python_checks(suite["checks"], tmp_path, 20)
    assert result["status"] == "pass", result
    assert result["checks"][2]["stdout"].strip() == "local build"
    for path in (".evidence/harness/node_modules/other/bin.js", ".evidence/../node_modules/unsafe.js"):
        with pytest.raises(ValueError):
            check_specs.prepare_check_scope({"checks": [{"script": "node", "args": [path]}]}, tmp_path)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_development_reuses_only_registered_parent_runner_with_local_inputs(tmp_path):
    from forchat.node_check_entries import parent_toolchain

    _fixture(tmp_path)
    tree = tmp_path / ".worktrees" / "child"
    tree.mkdir(parents=True)
    (tree / ".git").write_text("gitdir: test-only")
    (tree / "entry.test.tsx").write_text("import {it} from 'vitest'")
    checks = [{"script": "node", "args": ["../../node_modules/vitest/vitest.mjs", "run",
                                          "entry.test.tsx", "--environment", "jsdom"]},
              {"script": "node", "args": ["../../node_modules/typescript/bin/tsc",
                                          "--noEmit", "--jsx", "react-jsx", "entry.test.tsx"]}]
    raw = {"checks": checks, "candidate_files": ["entry.test.tsx"]}
    with pytest.raises(ValueError):
        check_specs.prepare_check_scope(raw, tree, local=True)
    with parent_toolchain(tree, tmp_path):
        normalized = check_specs.prepare_check_scope(raw, tree, local=True)
        assert normalized["baseline_files"] == ["entry.test.tsx"]
        assert normalized["checks"][0]["args"] == ["vitest", "run", "entry.test.tsx", "--environment", "jsdom"]
        assert normalized == check_specs.prepare_check_scope(normalized, tree, local=True)
        rows = run_python_checks(normalized["checks"], tree, 10)
        assert rows["status"] == "pass"
        assert "jsdom" in rows["checks"][0]["stdout"]
        for bad in ("../other/node_modules/vitest/vitest.mjs", "../../node_modules/bad/index.js",
                    "../../node_modules/vitest/../bad.js"):
            with pytest.raises(ValueError):
                check_specs.prepare_check_scope({"checks": [{"script": "node", "args": [bad]}]}, tree, local=True)
        with pytest.raises(ValueError):
            check_specs.prepare_check_scope(raw, tree)
        with pytest.raises(ValueError):
            check_specs.prepare_check_scope({"checks": [{"script": "vitest run ../outside.test.tsx"}]}, tree, local=True)
    assert run_python_checks(normalized["checks"], tree, 10)["status"] == "fail"


def test_vitest_environment_and_ignored_tool_folders_cannot_redirect_test_inputs(tmp_path):
    _fixture(tmp_path)
    flags = ["--environment", "jsdom", "--exclude", "**/.worktrees/**", "--exclude", "**/node_modules/**"]
    scope = _prepare(tmp_path, [{"script": "vitest", "args": ["run", "tests", *flags]}])
    assert scope["checks"][0]["args"] == ["vitest", "run", "tests/a.test.ts", "tests/b.test.ts", *flags]
    for flag, value in (("--environment", "../../custom.cjs"), ("--exclude", "**/*"), ("--exclude", "tests")):
        with pytest.raises(ValueError):
            _prepare(tmp_path, [{"script": "vitest", "args": ["run", "tests", flag, value]}])


def test_local_scope_recognizes_its_own_project_relative_checkout_prefix(tmp_path):
    directory = ".worktrees/run/owner/.worktrees/child"
    tree = tmp_path / directory
    _fixture(tree)
    raw = {"checks": [{"script": "node", "args": ["node_modules/vitest/vitest.mjs", "run", "tests"],
                       "cwd": directory}]}
    suite = check_specs.prepare_check_scope(raw, tree, local=True, checkout=directory)
    assert suite["checks"][0]["cwd"] == "."
    assert suite["checks"][0]["args"] == ["vitest", "run", "tests/a.test.ts", "tests/b.test.ts"]
    assert raw["checks"][0]["cwd"] == directory
    mismatch = check_specs.prepare_check_scope(raw, tree, local=True, checkout=directory + "-peer")
    assert check_specs.check_scope_problem(mismatch)


def test_foreign_dependency_link_reports_the_actual_scope_issue(tmp_path,monkeypatch):
    from forchat.checks import _installed_runner

    tree=tmp_path/"one"
    other=tmp_path/"two"
    tree.mkdir()
    other.mkdir()
    runner=tree/"node_modules/typescript/bin/tsc"
    real=type(tree).resolve
    monkeypatch.setattr(type(tree),"resolve",lambda p,*a,**kw: other/"bin/tsc" if p==runner else real(p,*a,**kw))
    with pytest.raises(FileNotFoundError, match="工作树外"):
        _installed_runner(tree,tree,"typescript/bin/tsc")
