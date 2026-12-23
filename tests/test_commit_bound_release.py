"""A frozen current-commit check still runs on reused packages and newly emitted records."""

import json
import shutil

import pytest
from test_build_inputs import CHECK, END, PATCH, PREPARE, REPORT, REVIEW, WAIT, correction
from test_requirement_coordinator import _run
from test_requirement_driven import _write_and_commit

pytestmark = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("git", "npm", "node")), reason="needs Git, npm and Node"
)

ARGV = ["npm", "run", "release"]
RELEASE = ("bash", {"command": ARGV})
OUTPUTS = ["release/example.zip", "release/release-manifest.json", "release/RELEASE-RECORD.md"]
TAIL = ["node", "scripts/release-record.mjs"]


def fixtures(*, tamper=False, hook=False):
    scripts = {"release": "node scripts/package.mjs && node scripts/release-record.mjs"}
    if hook:
        scripts["prerelease"] = "node scripts/pre.mjs"
    files = {
        "package.json": json.dumps({"name": "bundle", "scripts": scripts}),
        ".gitignore": "release/\n",
        "README.md": "Instructions.\n",
        "src/app.txt": "version one",
        "test_deliver.py": "assert True\n",
        "scripts/pre.mjs": "console.log('required step')",
        "scripts/package.mjs": """import fs from 'node:fs';
fs.mkdirSync('release',{recursive:true});
fs.appendFileSync('release/count','p');
fs.writeFileSync('release/example.zip',fs.readFileSync('src/app.txt'));""",
        "scripts/release-record.mjs": """import fs from 'node:fs';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
const file='example.zip';
const commit=execFileSync('git',['rev-parse','HEAD'],{encoding:'utf8'}).trim();
const body=fs.readFileSync('release/'+file);
const artifacts=[{file,bytes:body.length,sha256:createHash('sha256').update(body).digest('hex')}];
fs.writeFileSync('release/release-manifest.json',JSON.stringify({git:{commit,clean:true},pass:true,artifacts}));
fs.writeFileSync('release/RELEASE-RECORD.md',commit);
fs.appendFileSync('release/history','r');
"""
        + (
            "if(fs.readFileSync('release/history','utf8')==='rr')fs.appendFileSync('release/example.zip','bad');"
            if tamper
            else ""
        ),
        "scripts/verify-release.mjs": """import fs from 'node:fs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
const latest=execFileSync('git',['rev-parse','HEAD'],{encoding:'utf8'}).trim();
const manifest=JSON.parse(fs.readFileSync('release/release-manifest.json','utf8'));
assert.ok(process.argv.includes('--strict-commit'));
assert.equal(manifest.git.commit,latest);
assert.equal(fs.readFileSync('release/RELEASE-RECORD.md','utf8'),latest);
""",
    }
    strict = (
        "run_checks",
        {
            "check_scope": {
                "checks": [
                    {"name": "deliver", "script": "scripts/verify-release.mjs", "args": ["--strict-commit"]}
                ],
                "candidate_files": ["src/app.txt"],
            }
        },
    )
    report = ("report", {**REPORT[1], "delivery_commands": [{"command": ARGV, "outputs": OUTPUTS}]})
    work = [
        _write_and_commit("build entry", files),
        [CHECK],
        [report],
        *correction({"README.md": "Updated instructions, see release/RELEASE-RECORD.md.\n"}),
    ]
    return {"n001-root": [[PREPARE], [RELEASE], [strict], [PATCH], [WAIT], [RELEASE]], "n002-work": work}


def test_reuse_refreshes_only_the_embedded_record_step_and_still_requires_strict_review(tmp_path):
    steps = fixtures()
    # A recognized tail is not independently callable by the coordinator.
    steps["n001-root"].insert(-1, [("bash", {"command": TAIL})])
    steps["n001-root"] += [[RELEASE], [("run_checks", {})], [REVIEW], [REPORT]]
    steps["n003-reviewer"] = [[("run_checks", {})], [REPORT]]
    rt, root = _run(tmp_path, steps)
    try:
        folder = rt.workspace.root / "release"
        assert root.report.verdict == "PASS" and (folder / "count").read_text() == "p"
        assert (folder / "history").read_text() == "rr"
        initial, update = [
            e["delivery_command"] for e in rt.log.query(type="tool_result") if e.get("delivery_command")
        ]
        assert update["record_argv"] == TAIL and update["built_at"] == initial["commit"]
        assert update["record_at"] == update["commit"] != initial["commit"]
        assert initial["outputs"][OUTPUTS[0]] == update["outputs"][OUTPUTS[0]]
        assert initial["outputs"][OUTPUTS[1]] != update["outputs"][OUTPUTS[1]]
        assert [e["reason"] for e in rt.log.query(type="tool_rejected")] == ["delivery_command"]
        assert len(rt.log.query(type="command_outputs_reused")) == 1
        from forchat.insight_projection import empty_projection, project_event

        state = empty_projection()
        for event in rt.log.iter_events():
            project_event(state, event)
        assert len(state["activity"]["rows"][root.id]["packages"]) == 1
        for wid in (root.id, "n003-reviewer"):
            check = rt.log.query(type="checks_result", worker_id=wid)[-1]
            assert check["passed"] and check["receipt"]["checks"][0]["args"] == ["--strict-commit"]
            assert update["outputs"].items() <= check["receipt"]["candidate_files"].items()
    finally:
        rt.log.close()


@pytest.mark.parametrize("tamper", [True, False])
def test_a_modified_binary_cannot_pass_and_hooks_cannot_be_skipped(tmp_path, tamper):
    steps = fixtures(tamper=tamper, hook=not tamper)
    steps["n001-root"] += [[END]]
    rt, root = _run(tmp_path, steps)
    try:
        folder = rt.workspace.root / "release"
        results = [e for e in rt.log.query(type="tool_result") if e.get("delivery_command")]
        assert len(results) == 2
        if tamper:
            assert not results[-1]["passed"] and "example.zip" in results[-1]["result"]
            rejected = results[-1]["delivery_command"]
            assert rejected["exit_code"] == 0 and not rejected["missing"]
            assert "example.zip" in rejected["validation_error"]
            assert not root.check_receipt and not rt.log.query(type="command_outputs_reused")
        else:
            assert results[-1]["passed"] and "record_argv" not in results[-1]["delivery_command"]
            assert (folder / "count").read_text() == "pp"
    finally:
        rt.log.close()


def test_strict_check_first_bound_after_merge_requests_the_record_before_checking(tmp_path):
    steps = fixtures()
    root_steps = steps["n001-root"]
    first_check = root_steps.pop(2)
    root_steps.insert(-1, first_check)
    root_steps.extend([[("run_checks", {})], [REVIEW], [REPORT]])
    steps["n003-reviewer"] = [[("run_checks", {})], [REPORT]]
    rt, root = _run(tmp_path, steps)
    try:
        assert root.report.verdict == "PASS"
        checks = rt.log.query(type="checks_result", worker_id=root.id)
        assert len(checks) == 1 and checks[0]["passed"]
        responses = [
            e["result"]
            for e in rt.log.iter_events("tools")
            if e["type"] == "tool_result" and e.get("tool") == "run_checks" and e["worker_id"] == root.id
        ]
        assert "发布记录" in responses[0] and "release" in responses[0]
        assert (rt.workspace.root / "release/count").read_text() == "p"
    finally:
        rt.log.close()


def test_separately_declared_record_does_not_force_its_binary_producer_to_run_again(tmp_path):
    steps = fixtures()
    implementation = steps["n002-work"]
    package = next(a for _, a in implementation[0] if a.get("path") == "package.json")
    package["content"] = json.dumps({"scripts": {"release": "node scripts/package.mjs"}})
    implementation[2][0][1]["delivery_commands"] = [
        {"command": ARGV, "outputs": OUTPUTS[:1]},
        {"command": TAIL, "outputs": OUTPUTS[1:]},
    ]
    record = ("bash", {"command": TAIL})
    steps["n001-root"].insert(2, [record])
    steps["n001-root"].extend([[record], [("run_checks", {})], [REVIEW], [REPORT]])
    steps["n003-reviewer"] = [[("run_checks", {})], [REPORT]]
    rt, root = _run(tmp_path, steps)
    try:
        assert root.report.verdict == "PASS"
        assert (rt.workspace.root / "release/count").read_text() == "p"
        assert (rt.workspace.root / "release/history").read_text() == "rr"
        assert len(rt.log.query(type="command_outputs_reused")) == 1
    finally:
        rt.log.close()
