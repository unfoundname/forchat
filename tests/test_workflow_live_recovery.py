"""Regressions from real, nested project runs. All workspaces here are disposable."""
import hashlib
import json
from pathlib import Path

import pytest

from forchat.atomic_file import native_path
from forchat.isolation import workspace_scope
from forchat.tool_bridge import build


def test_file_tools_roundtrip_deep_slices_and_their_checkpoints(tmp_path):
    from forchat.check_evidence import candidate_fingerprints
    tools = build()
    rel = Path(".worktrees/project-maintenance-cafefeedbabe0001")
    for i in range(4):
        rel /= f"{i:020d}"
        if i < 3:
            rel /= ".worktrees"
    rel /= "src/renderer/app/views/overlays-contacts-friends.tsx"
    assert len(str(tmp_path / rel)) > 259
    name = rel.as_posix()
    def call(tool, **args):
        return tools[tool][1](json.dumps({"path":name, **args}))
    with workspace_scope(tmp_path):
        created = call("write", content="first")
        assert "已写入" in created, created
        result = call("edit", old_string="first", new_string="second",
                      expected_sha256=hashlib.sha256(b"first").hexdigest())
        assert "已编辑" in result, result
        assert json.loads(call("read", format="json"))["text"] == "second"
        backup = Path(native_path(tmp_path/".forchat-backups"/rel))
        assert backup.read_bytes() == b"first"
        assert "已写入" in call("write", content="third")
        assert backup.read_bytes() == b"second"
        assert "sha256 不匹配" in call("write", content="no", expected_sha256="0"*64)
        assert "third" in call("read")
        assert candidate_fingerprints(tmp_path,[name]) == {name:hashlib.sha256(b"third").hexdigest()}


def test_serialized_project_command_keeps_argv_timeout_and_worker_workdir(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit
    command = ["python","build.py","two words"]
    outcome = _report("export")
    check = {"checks":[{"script":"verify.py","name":"export"}],"candidate_files":["build.py"]}
    rt,root = _run(tmp_path,{
        "n001-root":[
            [("dispatch",{"children":[{"task":"build","acceptance_cases":["export"]}],"wait":True})],
            [("bash",{"command":json.dumps(command)})],
            [("report",{"summary":"Test ends before review","verdict":"FAIL"})]],
        "n002-work":[
            _write_and_commit("package",{"build.py":"import sys\nassert sys.argv[1:] == ['two words']\nprint('PACKAGE_OK')\n",
                                         "verify.py":"assert True\n"}),
            [("bash",{"command":command,"workdir":"."})],
            [("run_checks",check)],
            [("report",{**outcome[1],"delivery_commands":[command]})]],
    })
    try:
        calls=[r for r in rt.log.iter_events("tools") if r["type"]=="tool_result" and r["tool"]=="bash"]
        assert sum("PACKAGE_OK" in r["result"] and r["passed"] for r in calls)==2
        assert calls[-1]["delivery_command"]["argv"] == command
    finally:
        rt.log.close()


def test_locked_project_install_and_formal_build_have_a_usable_time_budget(tmp_path):
    from types import SimpleNamespace

    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.command_scope import parse_command_scope
    from forchat.workflows.delivery.delivery_commands import DeliveryPlan, delivery_command_problem
    from forchat.workflows.delivery.entry_command_plan import existing_project_command
    from forchat.worktree import initialize_snapshot_repository
    package = '{"name":"sample","scripts":{"build":"node build.js","test":"node verify.js"}}'
    (tmp_path/"package.json").write_text(package)
    (tmp_path/"package-lock.json").write_text('{"lockfileVersion":3}')
    (tmp_path/"service").mkdir()
    (tmp_path/"service/package.json").write_text(package)
    initialize_snapshot_repository(tmp_path)
    install = ["npm","ci","--no-audit","--no-fund"]
    assert existing_project_command(tmp_path,install,allow_script_args=True)
    assert existing_project_command(tmp_path,["npm","--prefix","service","test"],allow_script_args=True)
    for invalid in (["npm","install","junk"], install+["--prefix",".."], ["npm","--prefix","../service","test"],
                    ["pnpm","install","--frozen-lockfile"], ["git","reset","--hard"]):
        assert not existing_project_command(tmp_path,invalid,allow_script_args=True)
    previous = (tmp_path/"package-lock.json").read_bytes()
    (tmp_path/"package-lock.json").write_bytes(previous+b" ")
    assert not existing_project_command(tmp_path,install,allow_script_args=True)
    (tmp_path/"package-lock.json").write_bytes(previous)
    parent = WorkerInstance("root","root","Deliver")
    context = SimpleNamespace(workspace=SimpleNamespace(root=tmp_path),worktree_factory=SimpleNamespace(repo=tmp_path),
                              workers={},guard=None)
    build = ["npm","run","build"]
    plan = DeliveryPlan(commands=parse_command_scope([build]))
    for override in ({},{"timeout_seconds":951}):
        args = {"command":build, **override}
        assert not delivery_command_problem(context,parent,args,plan)
        assert args["timeout_seconds"] == override.get("timeout_seconds",600)


def test_coordinator_can_prepare_and_rebuild_an_already_merged_offer_during_followup(tmp_path):
    import shutil

    import pytest
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit
    if not shutil.which("npm"):
        pytest.skip("npm required")
    install = ["npm","ci","--no-audit","--no-fund"]
    build_cmd = ["npm","run","build"]
    report = _report("export")[1]
    incomplete = ("report",{"summary":"Need the final package digest","verdict":"FAIL"})
    offer = {"command":build_cmd,"outputs":["item.zip"]}
    rt,root = _run(tmp_path,{
        "n001-root":[
            [("dispatch",{"children":[{"task":"prepare","acceptance_cases":["export"]}],"wait":True})],
            [("send",{"worker_id":"n002-work","after_delivery":1,"message":"Update the final package digest."})],
            [("wait",{"worker_ids":["n002-work"]})],
            [("bash",{"command":install}),("bash",{"command":build_cmd})],
            [("dispatch",{"children":[{"template":"reviewer","task":"No review before checks."}]})],
            [incomplete]],
        "n002-work":[
            _write_and_commit("prepare",{
                "package.json":'{"name":"local","version":"1.0.0","scripts":{"build":"node build.js"}}',
                "package-lock.json":'{"name":"local","version":"1.0.0","lockfileVersion":3,"packages":{"":{"name":"local","version":"1.0.0"}}}',
                "build.js":"require('fs').writeFileSync('item.zip', 'generated')",
                "test.py":"assert True",
                ".gitignore":"node_modules/\nitem.zip\n"}),
            [("run_checks",{"checks":[{"script":"test.py"}],"candidate_files":["build.js"]})],
            [("report",{**report,"delivery_commands":[offer]})],
            [incomplete]],
    })
    try:
        receipts=[e["delivery_command"] for e in rt.log.query(type="tool_result",worker_id=root.id)
                  if e.get("passed") and e.get("delivery_command")]
        assert [r["argv"] for r in receipts]==[install,build_cmd]
        assert (rt.workspace.root/"item.zip").read_text()=="generated"
        assert root.report.verdict=="FAIL" and len(rt.workers)==2
        assert not rt.workers["n002-work"].report.delivery_commands
    finally:
        rt.log.close()


def test_only_a_receipt_for_the_same_output_can_skip_rebuilding_after_docs(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit
    command = ["python","build.py"]
    offer = {"command": command, "outputs":["out/app.zip"]}
    report = _report("export")
    done = ("report",{**report[1],"delivery_commands":[offer]})
    digest = hashlib.sha256(b"built-once").hexdigest()
    check = ("run_checks",{"check_scope":{"checks":[{"name":"export","script":"check.py"}],
                                         "candidate_files":["build.py"]}})
    rt, root = _run(tmp_path,{
        "n001-root":[
            [("dispatch",{"children":[{"task":"package result","acceptance_cases":["export"]}],"wait":True})],
            [("bash",{"command":command})],
            [("send",{"worker_id":"n002-work","after_delivery":1,"message":"Publish the actual artifact checksum only."})],
            [("wait",{})], [check],
            [("dispatch",{"children":[{"template":"reviewer","task":"Verify the generated package"}],"wait":True})],
            [report]],
        "n002-work":[
            _write_and_commit("entry",{"build.py":"from pathlib import Path\nPath('out').mkdir()\nPath('out/app.zip').write_bytes(b'built-once')",
                                        "check.py":"from pathlib import Path\nassert Path('build.py').is_file()",
                                        ".gitignore":"out/\n"}),
            [check],[done],
            _write_and_commit("record",{"docs/release.md":f"out/app.zip SHA-256 {digest}\n"}),
            [("run_checks",{})],[done]],
        "n003-reviewer":[[("run_checks",{})],[report]],
    })
    try:
        assert root.report.verdict=="PASS"
        assert rt.workers["n003-reviewer"].check_receipt.candidates["out/app.zip"]==digest
        assert len([r for r in rt.log.query(type="tool_result",worker_id=root.id) if "delivery_command" in r])==1
        merge=rt.log.query(type="slice_merged",worker_id=root.id)[-1]
        assert merge["retained_builds"][0]["commit"]==merge["previous"]
    finally:
        rt.log.close()


def test_a_truncated_child_keeps_its_identity_and_recovers_before_waking_parent(tmp_path):
    from test_requirement_driven import _report, _write_and_commit
    from test_requirement_plan import _workflow

    from forchat.primitives import Runtime, RunWorkspace
    from forchat.providers import FakeProvider, tool_chunks
    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository
    root=tmp_path/"project"
    root.mkdir()
    initialize_snapshot_repository(root,empty=True)
    observed=[]
    turns = [
        [("dispatch",{"children":[{"task":"Export result","acceptance_cases":["export"]}],"wait":True})],
        [("wait",{"worker_ids":["n002-work"]})],
        [("report",{"verdict":"FAIL","summary":"Stop before independent review."})],
    ]
    retry = [_write_and_commit("recover",{"result.txt":"ready","check.py":"assert True"}),
             [("run_checks",{"checks":[{"script":"check.py"}],"candidate_files":["result.txt"]})],
             [_report("export")]]
    def respond(messages):
        if "你的 worker id 是 n001-root" in messages[0]["content"]:
            observed.extend(m.get("content") for m in messages if m["role"]=="user")
            return tool_chunks(turns.pop(0))
        if sum("响应被 max_tokens 截断" in str(m.get("content")) for m in messages) < 3:
            return [{"choices":[{"delta":{},"finish_reason":"length"}]}]
        return tool_chunks(retry.pop(0))
    rt=Runtime(_workflow(),FakeProvider(respond),tmp_path/"events",external_tools=build(),workspace=RunWorkspace.at(root),
               worktree_factory=GitWorktreeFactory(root,root/".worktrees"))
    try:
        rt.start("Build an export")
        assert len(rt.log.query(type="response_truncated",worker_id="n002-work"))==3
        assert len(rt.workers)==2 and rt.workers["n002-work"].delivery==1
        assert (root/"result.txt").read_text()=="ready" and not retry
        assert not rt.log.query(type="worker_followup_started")
    finally:
        rt.log.close()


def test_requirement_worker_has_more_output_room_in_process_and_respects_an_explicit_limit(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives import Runtime
    from forchat.providers import tool_chunks
    from forchat.providers.deepseek import DeepSeekProvider
    from forchat.stream_exec import ProcessStreamFactory
    monkeypatch.delenv("FORCHAT_MAX_TOKENS",raising=False)
    stop = tool_chunks([("report",{"summary":"Budget test","verdict":"FAIL"})])
    captures=[]
    def stream(**params):
        captures.append(params.get("max_tokens"))
        return [SimpleNamespace(model_dump=lambda exclude_none, item=chunk:item) for chunk in stop]
    client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stream)))
    direct=DeepSeekProvider(api_key="test")
    direct._client=client
    explicit=DeepSeekProvider(api_key="test",max_tokens=4096)
    explicit._client=client
    transport=ProcessStreamFactory("deepseek-flash")
    requests=[]
    def child(payload,cancel):
        requests.append(json.loads(payload))
        yield from stop
    monkeypatch.setattr(transport,"_attempt",child)
    for i,(provider,factory) in enumerate([(direct,None),(explicit,None),(direct,transport)]):
        rt=Runtime(_workflow(),provider,tmp_path/str(i),external_tools=build(),model="deepseek-flash",stream_factory=factory)
        try:
            rt.start("Budget")
        finally:
            rt.log.close()
    list(direct.stream("deepseek-flash",[{"role":"user","content":"ordinary chat"}]))
    assert captures==[None,4096,None]
    assert requests[0]["max_output_tokens"] is None


def test_native_node_check_needs_no_python_wrapper_and_is_replayed_by_reviewer(tmp_path):
    import shutil

    import pytest
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit

    from forchat.check_specs import check_scope_problem
    from forchat.policy import Policy
    if not shutil.which("node"):
        pytest.skip("node required")
    source="tests/total.test.mjs"
    check={"checks":[{"name":"total","script":source}],"candidate_files":["total.mjs",source]}
    assert not check_scope_problem(check)
    assert not Policy(tmp_path).check("run_checks",json.dumps(check))
    assert Policy(tmp_path).check("run_checks",json.dumps({"checks":[{"script":"start.cmd"}]}))
    result=_report("total")
    rt,root=_run(tmp_path,{
        "n001-root":[[("dispatch",{"children":[{"task":"sum","acceptance_cases":["total"]}],"wait":True})],
                     [("run_checks",{"check_scope":check})],
                     [("dispatch",{"children":[{"task":"check total","template":"reviewer"}],"wait":True})],
                     [result]],
        "n002-work":[_write_and_commit("sum",{
            "total.mjs":"export function total(x,y){return x+y}",
            source:"import {total} from '../total.mjs'; import assert from 'node:assert/strict'; assert.equal(total(3,4),7);",
        }),[("run_checks",check)],[result]],
        "n003-reviewer":[[("run_checks",{})],[result]]})
    try:
        assert root.report.verdict=="PASS"
        assert all(w.check_receipt.checks[0]["script"].endswith(source) for w in rt.workers.values())
        assert root.check_receipt.baseline==rt.workers["n003-reviewer"].check_receipt.baseline
        (rt.workspace.root/source).write_text("process.exitCode = 7")
        assert not root.check_receipt.current()
    finally:
        rt.log.close()


def test_coverage_feedback_names_missing_and_unbound_targets_before_reexecution(tmp_path):
    import pytest
    from test_requirement_driven import _case

    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.dispatch_acceptance import prepare_cases
    root=WorkerInstance("n001-root","root","Export data")
    scope={"checks":[{"name":"suite","script":"check.py","covers":["save","not a goal"]}],
           "candidate_files":["main.py"]}
    with pytest.raises(ValueError) as caught:
        prepare_cases({"acceptance_cases":[_case("save"),_case("recover")]}, "states",root,scope,tmp_path,None,[],grouped=True)
    assert "recover" in str(caught.value) and "not a goal" in str(caught.value)


def test_accepted_command_cannot_hide_which_candidates_changed(tmp_path):
    from forchat.check_evidence import read_check_evidence
    tools = build()
    for end in ("write_bytes(b'new frame')", "unlink()"):
        files = ["app.bin", "release-record.md", "narrow-window.png"]
        for name in files:
            (tmp_path/name).write_bytes(b"original")
        (tmp_path/"check.py").write_text("from pathlib import Path\n"
            "Path('release-record.md').write_text('timestamp changed')\n"
            f"Path('narrow-window.png').{end}\n")
        with workspace_scope(tmp_path):
            result = tools["run_checks"][1](json.dumps({
                "checks":[{"script":"check.py"}], "candidate_files":files}))
        assert result.startswith("验收总结果：FAIL") and not read_check_evidence(result)
        assert "release-record.md" in result and "narrow-window.png" in result, result
        assert "app.bin" not in result


@pytest.mark.parametrize("partial_batch", [False, True])
def test_two_truncations_use_one_direct_retry_then_restore_normal_generation(tmp_path, partial_batch):
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives import Runtime
    from forchat.providers import tool_chunks
    from forchat.providers.deepseek import DeepSeekProvider
    from forchat.stream_exec import ProcessStreamFactory

    capped = [{"choices": [{"delta": {}, "finish_reason": "length"}]}]
    answer = tool_chunks([("rename", {"name": "smaller action"})])
    end = tool_chunks([("report", {"summary": "test complete", "verdict": "FAIL"})])
    direct = DeepSeekProvider(api_key="test")
    transport = ProcessStreamFactory("deepseek-flash")
    for label, factory in (("direct", None), ("process", transport)):
        requests, modes = [], []
        tail = [{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"unfinished",
                 "function":{"name":"dispatch","arguments":"{\"children\":"}}]}}]}, *capped]
        replies = iter([capped, tail if partial_batch else capped, answer, end])

        def stream(**params):
            requests.append(list(params["messages"]))
            modes.append(params["extra_body"]["thinking"]["type"] == "disabled")
            return [SimpleNamespace(model_dump=lambda exclude_none, item=x: item) for x in next(replies)]

        def child(payload, cancel):
            request = json.loads(payload)
            requests.append(request["messages"])
            modes.append(request.get("direct_retry", False))
            yield from next(replies)

        transport._attempt = child
        direct._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stream)))
        rt = Runtime(_workflow(), direct, tmp_path / label, external_tools=build(),
                     model="deepseek-flash", stream_factory=factory)
        try:
            rt.start("Develop a new project")
            assert modes == [False, False, True, False]
            assert all(e["tool_call_id"]!="unfinished" for e in rt.log.query(type="tool_call"))
            assert requests[-1][-2]["reasoning_content"] == ""
            assert requests[1][-1] != requests[2][-1]
            starts = rt.log.query(type="round_start")
            assert len({(r["system_sha256"], r["tools_sha256"]) for r in starts}) == 1
            assert not rt.log.query(type="truncated_output_giveup")
        finally:
            rt.log.close()


def test_direct_recovery_does_not_depend_on_template_or_approval_stage():
    from forchat.primitives.retry_policy import direct_recovery

    assert not direct_recovery(0) and not direct_recovery(1)
    assert direct_recovery(2) and direct_recovery(8)
