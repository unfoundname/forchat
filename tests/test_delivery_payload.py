"""A test-only transition still requires a clean build, the approved verifier and a new release record."""

import hashlib
import json
import shutil
from types import SimpleNamespace

import pytest
from test_package_reuse import TEST, _commit, _project
from test_package_reuse import pytestmark as git_required

from forchat.check_evidence import file_fingerprints
from forchat.workflows.command_scope import ScopedCommand
from forchat.workflows.delivery.delivery_commands import DeliveryPlan
from forchat.workflows.delivery.delivery_inputs import build_signature, carry_builds
from forchat.worktree import GitWorktreeFactory, git_at

pytestmark = git_required
BUILD = ("npm", "run", "build")
PACK = ("npm", "run", "release")
CHECK = ("npm", "run", "verify:release")
APP = "dist/app.js"
MANIFEST = "release/release-record.json"
ARCHIVE = "release/app.zip"


def digest(path):
    return {"size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def transition(root, *, signed=False, mode=None):
    package = {"scripts":{"build":"node scripts/build.mjs", "release":"node scripts/pack.mjs",
                           "verify:release":"node scripts/verify-release.mjs"}}
    if mode == "hook":
        package["scripts"]["prerelease"] = "node scripts/check.mjs"
    first = _project(root, **{
        "scripts/pack.mjs":"import '../tests/feature/login.test.ts'" if mode=="package_uses_tests" else "doBuild();",
        "package.json":json.dumps(package), "electron-builder.yml":None, ".gitignore":"release/\ndist/\n",
        "scripts/build.mjs":"", "scripts/verify-release.mjs":"console.log('verify')",
    })
    for name in (APP, ARCHIVE):
        (root/name).parent.mkdir(exist_ok=True)
        (root/name).write_bytes(b"candidates")
    files = {APP:digest(root/APP)}
    tree = git_at(root,"rev-parse","HEAD^{tree}",timeout=5).stdout.strip()
    record = {
        "format":1, "commit":first, "tree":tree, "signed":signed, "builtAt":"yesterday",
        "build":{"appFiles":files}, "toolchain":{"lock":digest(root/"package-lock.json")},
        "artifacts":{"bundle":{"name":"app.zip", **digest(root/ARCHIVE), "payload":{"appFiles":files}}},
    }
    (root/MANIFEST).write_text(json.dumps(record),encoding="utf8")
    receipt = dict(argv=list(PACK), commit=first, exit_code=0, outputs=file_fingerprints(root,[ARCHIVE,MANIFEST]),
                   input_sha256=build_signature(root,first,PACK))
    second = _commit(root, TEST, "assert(1 === 1)")
    return first,second,receipt


def prepare(root, first, second, receipt, *, verified=True, built=True, permitted=True):
    checks = [TEST] if verified else []
    saved = carry_builds(root,first,[TEST],[receipt],second,verified_checks=checks)
    if not saved:
        return None
    plan = DeliveryPlan(commit=second, commands=(ScopedCommand(CHECK),) if permitted else (),
                        origins={BUILD: second} if built else {}, records_pending={PACK:saved[0]},
                        output_proofs=file_fingerprints(root,[APP]))
    worker = SimpleNamespace(check_scope={"checks":[{"script":p} for p in checks]})
    return plan.record_step(SimpleNamespace(workspace=SimpleNamespace(root=root)),worker,list(PACK))


def test_reuse_records_actual_build_origin_and_requires_current_payload_verification(tmp_path):
    first,second,receipt = transition(tmp_path)
    step = prepare(tmp_path,first,second,receipt)
    assert step and step.command == CHECK
    path = tmp_path/MANIFEST
    assert json.loads(path.read_bytes())["commit"] == first
    with step.stage(tmp_path):
        new = json.loads(path.read_bytes())
        assert new["commit"] == second and new["builtFrom"]["commit"] == first
        assert new["builtAt"] == "yesterday"
    verified = dict(commit=second,exit_code=0,outputs=file_fingerprints(tmp_path,[ARCHIVE,MANIFEST]))
    _,proof = step.finish(tmp_path,GitWorktreeFactory,verified,"verified")
    assert proof["built_at"] == first and proof["record_at"] == second
    assert proof["outputs"][ARCHIVE] == receipt["outputs"][ARCHIVE]
    assert proof["record_argv"] == list(CHECK) and proof["argv"] == list(PACK)
    assert not proof.get("verify_payload")


@pytest.mark.parametrize("failure", ["signed", "archive", "app", "extra", "unbound", "no_build", "no_verify",
                                    "hook", "stale", "new_source", "declared", "package_uses_tests"])
def test_unproved_bytes_or_changed_inputs_require_full_packaging(tmp_path, failure):
    first, second, receipt = transition(tmp_path, signed=failure=="signed", mode=failure)
    if failure == "archive":
        (tmp_path/ARCHIVE).write_bytes(b"tampered")
    if failure == "app":
        (tmp_path/APP).write_bytes(b"recompiled")
    if failure == "extra":
        (tmp_path/"dist/extra").write_bytes(b"another resource")
    if failure == "stale":
        (tmp_path/MANIFEST).write_text("{}",encoding="utf8")
    if failure == "new_source":
        second = _commit(tmp_path,"src/index.ts","export const x = 2")
    if failure == "declared":
        receipt["inputs"] = ["tests"]
        receipt["input_sha256"] = build_signature(tmp_path,first,PACK,["tests"])
    assert not prepare(tmp_path,first,second,receipt,verified=failure!="unbound",
                       built=failure!="no_build",permitted=failure!="no_verify")


@pytest.mark.parametrize("failure", ["exit", "abort", "changed", "record_missing", "during_build_change"])
def test_failed_refresh_cannot_become_a_receipt_or_replace_the_original(tmp_path, failure):
    first, second, receipt = transition(tmp_path)
    step = prepare(tmp_path,first,second,receipt)
    record = tmp_path/MANIFEST
    original = record.read_bytes()
    if failure=="abort":
        with pytest.raises(InterruptedError), step.stage(tmp_path):
            raise InterruptedError()
    else:
        with step.stage(tmp_path):
            if failure=="changed":
                (tmp_path/ARCHIVE).write_bytes(b"tampered")
            if failure=="record_missing":
                record.unlink()
            if failure=="during_build_change":
                (tmp_path/APP).write_bytes(b"late change")
        observed = file_fingerprints(tmp_path,[ARCHIVE,MANIFEST]) or {}
        result = dict(commit=second,exit_code=1 if failure=="exit" else 0,outputs=observed,
                      missing=[MANIFEST] if not observed else [])
        _, proof = step.finish(tmp_path,GitWorktreeFactory,result,"failure")
        assert not proof.get("record_at") and (proof["exit_code"] or proof.get("validation_error") or proof["missing"])
    if failure!="record_missing":
        assert record.read_bytes() == original


@pytest.mark.skipif(not shutil.which("npm"), reason="needs npm")
def test_workflow_uses_existing_verifier_then_reviews_the_new_candidate(tmp_path):
    from test_build_inputs import CHECK as LOCAL
    from test_build_inputs import PATCH, PREPARE, REPORT, REVIEW, WAIT, correction
    from test_requirement_coordinator import _run
    from test_requirement_driven import _write_and_commit

    package = {"scripts":{"build":"node scripts/build.mjs","release":"node scripts/release.mjs",
                           "verify:release":"node scripts/verify-release.mjs"}}
    common = """import fs from 'node:fs';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
const git = rev => execFileSync('git',['rev-parse',rev],{encoding:'utf8'}).trim();
const digest = p => ({size:fs.statSync(p).size,sha256:createHash('sha256').update(fs.readFileSync(p)).digest('hex')});
const appFiles={'dist/app.js':digest('dist/app.js')};
const record='release/release-record.json';
"""
    files = {
        "package.json":json.dumps(package),".gitignore":"dist/\nrelease/\n","package-lock.json":"{}",
        TEST:"if(false) throw Error('test')","test_deliver.py":"assert True", "src/app.txt":"bundle",
        "scripts/build.mjs":"import fs from 'node:fs'; fs.mkdirSync('dist',{recursive:true});"
                           "fs.copyFileSync('src/app.txt','dist/app.js')",
        "scripts/release.mjs":common+"""fs.mkdirSync('release',{recursive:true});
fs.appendFileSync('release/count','p');
fs.copyFileSync('dist/app.js','release/app.zip');
fs.writeFileSync(record,JSON.stringify({format:1,commit:git('HEAD'),tree:git('HEAD^{tree}'),signed:false,
 builtAt:'today',toolchain:{lock:digest('package-lock.json')},build:{appFiles},
 artifacts:{portable:{name:'app.zip',...digest('release/app.zip'),payload:{appFiles}}}}));""",
        "scripts/verify-release.mjs":common+"""const r=JSON.parse(fs.readFileSync(record));
if(r.commit!==git('HEAD')||r.tree!==git('HEAD^{tree}')||digest('release/app.zip').sha256!==r.artifacts.portable.sha256)
  throw Error('invalid candidate');"""
    }
    offers = [{"command":list(BUILD),"outputs":[APP]}, {"command":list(PACK),"outputs":[ARCHIVE,MANIFEST]}, list(CHECK)]
    report = ("report",{**REPORT[1],"delivery_commands":offers})
    verify = ("run_checks",{"check_scope":{
        "checks":[{"name":"content","script":TEST,"args":["node","--test",TEST],"covers":["deliver"]},
                  {"name":"deliver","script":"package.json","args":list(CHECK),"covers":["deliver"]}],
        "candidate_files":["src/app.txt",TEST]}})
    build = ("bash",{"command":list(BUILD)})
    release = ("bash",{"command":list(PACK)})
    rt,root = _run(tmp_path,{
        "n001-root":[[PREPARE],[build],[release],[verify],[PATCH],[WAIT],[build],[release],
                     [("run_checks",{})],[REVIEW],[REPORT]],
        "n002-work":[_write_and_commit("setup",files),[LOCAL],[report],
                     *correction({TEST:"if(false) throw Error('extra')\n"})],
        "n003-reviewer":[[("run_checks",{})],[REPORT]],
    })
    try:
        log = rt.log.query(type="tool_result",worker_id=root.id)
        assert root.report.verdict=="PASS", [x['result'][:145] for x in log]
        assert (rt.workspace.root/"release/count").read_text()=="p"
        payload = [e["delivery_command"]for e in log if e.get("delivery_command",{}).get("record_argv")]
        assert len(payload)==1
        for wid in (root.id,"n003-reviewer"):
            checks = rt.log.query(type="checks_result",worker_id=wid)[-1]
            assert checks["passed"] and payload[0]["outputs"].items() <= checks["receipt"]["candidate_files"].items()
    finally:
        rt.log.close()
