"""Exercise the tool set offered to a model, including a real multi-level Git delivery."""
import hashlib
import json
import re
from collections import defaultdict

from test_requirement_driven import _scenario
from test_requirement_plan import _workflow

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

CORE = {"board", "rename", "read", "run_code", "write", "edit", "bash", "dispatch", "report", "compress",
        "wait", "send", "inspect", "contract", "run_checks", "browser"}


def test_nested_same_file_edit_keeps_both_replacements_in_one_atomic_request():
    import pytest

    from forchat.workflows.model_tools import model_call
    template = _workflow().workers["work"]
    args = {"path":"target.ts","old_string":"A","new_string":"B",
            "edit":{"path":"target.ts","old_string":"C","new_string":"D"}}
    op, payload = model_call(None,None,template,"edit",args)
    assert op == "edit" and payload=={"path":"target.ts","edits":[
        {"old_string":"A","new_string":"B"}, {"old_string":"C","new_string":"D"}]}
    with pytest.raises(ValueError):
        model_call(None,None,template,"edit",{**args,"edit":{**args["edit"],"path":"other.ts"}})


def test_split_check_fields_become_one_scope_without_silently_losing_pinned_files():
    import pytest

    from forchat.workflows.model_tools import model_call
    template = _workflow().workers["root"]
    scope = {"checks":[{"name":"release","script":"check.py"}]}
    opts = {"check_scope":scope,"candidate_files":["data.txt"],"timeout_seconds":300}
    name, payload = model_call(None,None,template,"run_checks",opts)
    assert name=="run_checks" and payload=={"check_scope":{**scope,"candidate_files":["data.txt"],"timeout_seconds":300}}
    with pytest.raises(ValueError,match="candidate_files"):
        model_call(None,None,template,"run_checks",{**opts,"check_scope":{**scope,"candidate_files":["other"]}})


def test_implementation_can_echo_exact_goal_names_without_replacing_assigned_criteria():
    import pytest

    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.model_tools import model_call
    from forchat.workflows.report_cases import normalize_case_report
    worker=WorkerInstance("w","work","Check", dispatch_preflight={"acceptance_cases":[{"name":"first"},{"name":"last"}]})
    template=_workflow().workers["work"]
    local={"checks":[{"script":"check.py"}],"candidate_files":["result.txt"]}
    _, args = model_call(None,worker,template,"run_checks",{**local, "check_scope":["first","last"]})
    assert args == local
    for value in (["first"],["last","unknown"]):
        with pytest.raises(ValueError,match="check_scope"):
            model_call(None,worker,template,"run_checks",{**local,"check_scope":value})
    verdict = normalize_case_report(worker, {"case_results":{"first":{
        "status":"passed", "observation":"Checked.", "observation_detail":"Only the test fixture ran."}}})
    assert verdict["case_results"]["first"]=={"status":"passed","observation":"Checked.\nOnly the test fixture ran."}


def test_truncation_preserves_the_delegation_decision_before_coding(tmp_path):
    from test_requirement_plan import _specs

    from forchat.primitives.types import WorkerInstance
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path/"events", external_tools=build())
    worker = WorkerInstance("n002-work", "work", "Deliver reports and statistics", parent_id="n001-root", depth=1,
                            dispatch_preflight={"acceptance_cases":[{"name":"reports"},{"name":"statistics"}]})
    try:
        template = rt.wf.workers["work"]
        system = rt._initial_messages(worker,template)[0]["content"]
        capabilities = next(line for line in system.splitlines() if "本模板的能力" in line)
        assert "run_checks" in capabilities and "browser" in capabilities
        assert "只读复验" in system
        opening = _specs(rt, worker)
        assert set(opening) == CORE
        worker.steps += 1
        assert set(_specs(rt, worker)) == CORE
        early = rt._truncation_notice(worker, template)
        assert "dispatch" in early and "write" not in early and "自己" in early
        retry = rt._truncation_notice(worker, template, attempt=2)
        assert retry != early and "一个文件" in retry and "dispatch" in retry
        root = WorkerInstance("n001-root", "root", "Deliver", depth=0)
        first = rt._truncation_notice(root, rt.wf.workers["root"])
        again = rt._truncation_notice(root, rt.wf.workers["root"], attempt=2)
        assert "dispatch" in first and first != again and "shared" in again and "write" not in again
        assert _specs(rt, worker) == opening
        worker.written_paths.append("stats.py")
        assert "write" in rt._truncation_notice(worker, template)
        active = _specs(rt, worker)
        assert "progress_only" in active["send"]["properties"]
        assert active == opening
        worker.written_paths.clear()
        worker.depth = rt.max_depth
        assert "dispatch" not in rt._truncation_notice(worker, template)
        assert "dispatch" not in _specs(rt, worker)
    finally:
        rt.log.close()


def test_library_and_read_only_inventory_use_the_same_public_names():
    from test_requirement_driven import FLOW, WORKFLOWS

    from forchat.template_inventory import workflow_templates, workflow_worker_detail
    from forchat.workflows.model_tools import tool_library
    names = [s["function"]["name"] for s in tool_library(build())]
    assert len(names) == len(set(names))
    hidden = {"spawn","spawn_batch","read_image","git","write_file","edit_file","page_interact",
              "wait_workers","send_worker","run_command","read_worker_report","restart"}
    assert CORE | {"wait","send","inspect","contract","record","browser","mcp__visual__analyze"} <= set(names)
    assert not hidden.intersection(names)
    item = {"id": FLOW, "path":str(WORKFLOWS/FLOW)}
    info = workflow_worker_detail(item, "work")
    node = next(n for n in workflow_templates([item])[0]["nodes"] if n["name"]=="work")
    assert info["modelTools"] == node["tools"]
    assert not hidden.intersection(node["tools"])
    assert "read_image" in info["effective"]["tools"]  # maintain the exact grants for round trips


def test_workflow_lab_uses_the_packages_own_read_only_reviewer_cases(tmp_path):
    from types import SimpleNamespace

    from test_requirement_driven import FLOW, WORKFLOWS

    from forchat.workflow_lab import WorkflowLab
    lab = WorkflowLab(SimpleNamespace(runs_root=tmp_path))
    cases, integration, error = lab._inventory({"path":str(WORKFLOWS/FLOW),"entry":"workflow.json"},_workflow())
    assert not error and integration
    assert list(cases["reviewer"]) == ["readings-faulty-candidate"]


def test_public_tool_translation_does_not_edit_contracts_or_notes():
    from forchat.primitives.tool_context import tool_context
    source = "Reference: spawn(args), wait_workers, read_image, read_contracts"
    for name in ("contract","record","read"):
        assert tool_context({"name":name,"arguments":'{"action":"read"}'}, source)==source


def test_worker_receives_literal_acceptance_names_in_every_handoff():
    from forchat.primitives.tool_context import tool_context
    names = "migration-integrity-restart、restart、io:read_image、spawn_batch、save-write_file"
    for tool, text in (
        ("dispatch", "主需求验收已固定：" + names + "。"),
        ("wait", "已签收的验收项：" + names),
        ("report", "缺少 " + names),
        ("run_checks", "错误：缺少 " + names),
    ):
        assert names in tool_context({"name": tool}, text)


def test_implicit_wait_selects_a_repair_even_after_previous_review(tmp_path, monkeypatch):
    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.model_tools import wait_args
    project = tmp_path/"project"
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path/"events", external_tools=build(),
                 workspace=RunWorkspace.at(project),worktree_factory=GitWorktreeFactory(project, project/".worktrees"))
    parent = WorkerInstance("n001-root","root","Ship")
    template = rt.wf.workers["root"]
    first = WorkerInstance("n002-work","work","A",parent_id=parent.id,status="done")
    second = WorkerInstance("n003-work","work","B",parent_id=parent.id,status="running")
    review = WorkerInstance("n004-reviewer","reviewer","Check",parent_id=parent.id,status="done")
    rt.workers.update({w.id:w for w in (parent,first,second,review)})
    rt._root_id = parent.id
    rt._dispatched_parents.add(parent.id)
    try:
        for owner in (first,second):
            rt.log.append("slice_merged",worker_id=parent.id,owner=owner.id,owner_delivery=1)
        second.delivery = 2
        args = {"until":"any", "wait":True, "timeout_seconds":300}
        scans = []
        events = rt.log.iter_events

        def count(stream="events"):
            scans.append(stream)
            yield from events(stream)

        monkeypatch.setattr(rt.log, "iter_events", count)
        normalized = wait_args(rt,parent,template,args)
        assert scans == ["events"]
        assert normalized["worker_ids"] == [second.id] and normalized["merge"] and normalized["include_receipts"]
        assert "wait" not in normalized and normalized["timeout_seconds"] == 300
        assert args == {"until":"any", "wait":True, "timeout_seconds":300}
        assert "merge" not in wait_args(rt,parent,template,{"worker_ids":[review.id]})
    finally:
        rt.log.close()


def test_failed_batch_does_not_publish_a_phantom_contract(tmp_path):
    from test_requirement_coordinator import _run
    req = {"shared":"No owner", "children":[{"task":"Owner","acceptance_cases":[{"name":"no setup"}]}],
           "acceptance_cases":["Can open input"]}
    rt, root = _run(tmp_path, {"n001-root":[[("dispatch",req)],[("report",{"summary":"Stop","verdict":"FAIL"})]]})
    try:
        assert len(rt.workers)==1 and not root.dispatch_preflight
        assert not rt.log.query(type="contract_written") and not rt.state.get("contracts")
    finally:
        rt.log.close()


def test_shared_interface_reaches_all_owners_before_their_first_turn(tmp_path):
    from test_requirement_coordinator import _run
    request = {"shared": "One row is one integer, UTF-8. " + "field " * 160 + "Fixture: [3, 4].",
               "children": [
        {"task": text, "acceptance_cases": [goal]} for text,goal in (("Count rows","two"),("Sum values","seven"))
    ]}
    stop = ("report", {"verdict":"FAIL","summary":"Test boundary"})
    starts = {}
    def before(system):
        key = re.search(r"你的 worker id 是 (n\d+-\w+)",system)[1]
        starts.setdefault(key,system)
    rt, root = _run(tmp_path, {
        "n001-root":[[("dispatch",request)],[("wait",{})],[stop]],
        "n002-work":[[stop]],"n003-work":[[stop]],
    }, before_turn=before)
    try:
        for uid in ("n002-work","n003-work"):
            assert request["shared"] in starts[uid]
            assert "spawn_batch" not in starts[uid] and "wait_workers" not in starts[uid]
        assert len(rt.log.query(type="contract_written")) == 1
        assert rt.log.query(type="contract_written")[0]["worker_id"] == root.id
        assert set(rt.workers)==set(starts)
    finally:
        rt.log.close()


def test_image_and_text_use_one_read_with_reference_promotion(tmp_path, monkeypatch):
    from PIL import Image
    monkeypatch.setenv("FORCHAT_VISION", "1")
    workspace = RunWorkspace.at(tmp_path / "project")
    Image.new("RGB", (20, 15), "blue").save(workspace.root / "sample.png")
    (workspace.root / "notes.md").write_text("hello", encoding="utf8")
    external = build()
    wf = WorkflowDef.from_dict({"name": "read", "entry": "reader", "limits": {"shared_workspace": True}, "workers": {
        "reader": {"role": "Read files.", "tools": ["read", "read_image", "report"], "explicit_tools": True},
    }}, tmp_path, known_tools=set(external))
    observed = []
    def respond(messages):
        if not observed:
            observed.append("opened")
            return tool_chunks([("read", {"path": "notes.md"}),
                                ("read", {"path": "sample.png", "reference": True,"limit":3,"offset":1})])
        observed.extend(messages[-3:])
        return tool_chunks([("report", {"summary":"done", "verdict":"PASS"})])

    rt = Runtime(wf, FakeProvider(respond), tmp_path / "run", workspace=workspace, external_tools=external)
    try:
        assert rt.start("Inspect files").report.verdict == "PASS"
        assert "hello" in observed[1]["content"]
        assert observed[-1]["content"][1]["image_url"]["url"].startswith("data:image/png;")
        assert set(x["function"]["name"] for x in rt._tool_specs(wf.workers["reader"])) == {"read","report","compress"}
    finally:
        rt.log.close()


def test_same_dispatch_handles_one_owner_and_parallel_children_then_joins(tmp_path):
    from forchat.policy import Policy
    scripts = _scenario(False)
    scripts["n001-root"].pop(1)
    reference = "forchat-input/task/brief.json"
    for turns in scripts.values():
        for turn in turns:
            for name, args in turn:
                if name == "run_checks" and "check_scope" in args:
                    args["check_scope"]["baseline_files"] = [reference]
    seen = defaultdict(list)
    headers = defaultdict(set)
    advertised = {}
    violations = []

    class Recorder(FakeProvider):
        def stream(self, model, messages, tools=None):
            worker = re.search(r"你的 worker id 是 (n\d+-\w+)", messages[0]["content"])[1]
            headers[worker].add(json.dumps([messages[0], tools], ensure_ascii=False))
            listing = next(line for line in messages[0]["content"].splitlines() if line.startswith("本模板的能力："))
            advertised[worker] = listing.split("：", 1)[1].split("。", 1)[0].split(", ")
            schema = {s["function"]["name"]: s["function"]["parameters"] for s in tools}
            seen[worker].append(schema)
            commands = []
            for name, args in scripts[worker].pop(0):
                if name == "spawn_batch":
                    name = "dispatch"
                    for child in args["children"]:
                        if child.get("template") == "work":
                            child.pop("template")
                            child.pop("dedupe_key")
                if name == "wait_workers":
                    name, args = "wait", {"worker_ids": args["worker_ids"]}
                if name not in schema:
                    violations.append((worker, name, list(schema)))
                commands.append((name, args))
            yield from FakeProvider([tool_chunks(commands)]).stream(model, messages, tools)

    project = tmp_path / "project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    brief = project / reference
    brief.parent.mkdir(parents=True)
    brief.write_bytes(b"{}")
    handoff = ((reference, hashlib.sha256(brief.read_bytes()).hexdigest()),)
    runtime = Runtime(_workflow(), Recorder([]), tmp_path / "events", external_tools=build(),
                      workspace=RunWorkspace.at(project), guard=Policy(project).check,
                      worktree_factory=GitWorktreeFactory(project, project / ".worktrees" / "test", handoff))
    try:
        root = runtime.start("Deliver the joined summary.")
        assert not violations, violations
        assert root.report.verdict == "PASS" and not any(scripts.values())
        assert {k: len(v) for k, v in headers.items()} == dict.fromkeys(scripts, 1)
        assert advertised == {k: list(turns[0]) for k, turns in seen.items()}
        expected = CORE
        for key in ("n002-work", "n003-work", "n004-work"):
            assert set(seen[key][0]) == expected
            assert "command_plan" not in seen[key][0]["send"]["properties"]
        assert set(seen["n001-root"][0]) == expected | {"glob", "write_artifact"}
        assert set(seen["n005-reviewer"][0]) == {"rename", "read", "bash", "run_code", "contract", "run_checks", "browser", "report", "compress"}
        assert len(runtime.log.query(type="slice_merged")) == 3
        assert all(w.check_receipt.references == [reference] for w in runtime.workers.values())
        assert (project / "total.txt").read_text() == "7"
        assert (project / "count.txt").read_text() == "2"
        assert "dispatch" not in seen["n005-reviewer"][0]
        assert len([e for e in runtime.log.iter_events("tools")
                    if e["type"] == "tool_call" and e["tool"] == "dispatch"]) == 3
    finally:
        runtime.log.close()


def test_handoff_is_only_shared_while_exactly_pinned(tmp_path):
    import pytest

    from forchat.workflows.dispatch_paths import local_baselines, worker_tool_paths
    key = "forchat-input/req/brief.json"
    location = tmp_path / key
    location.parent.mkdir(parents=True)
    location.write_bytes(b"issued")
    factory = GitWorktreeFactory(tmp_path, tmp_path / ".worktrees",
                                 ((key, hashlib.sha256(b"issued").hexdigest()),))
    requested = {"path": ".worktrees/w/" + key}
    binding = {"slice_checkout": ".worktrees/w"}
    def resolve(name):
        return worker_tool_paths(binding, name, requested, project=tmp_path, factory=factory)["path"]
    assert resolve("read") == key
    assert resolve("write_file") == requested["path"]
    scope = {"baseline_files": [key, "fixture.txt"]}
    assert local_baselines(factory, scope) == ["fixture.txt"]
    location.write_bytes(b"changed")
    with pytest.raises(ValueError, match="交接"):
        local_baselines(factory, scope)
    assert resolve("read") != key


def test_inherited_and_local_screenshot_paths_are_distinct(tmp_path):
    from test_requirement_coordinator import _run
    shared = ".screenshots/badges.png"
    visual = {"name":"Badges","setup":"Print","expected":"Readable","required_image":shared}
    request = {"acceptance_cases":[visual], "children":[{"task":"Prepare name badges",
               "acceptance_cases":["Badges", {**visual, "name":"Narrow preview"}]}]}
    stop = ("report", {"verdict":"FAIL","summary":"Stop after handoff"})
    rt, root = _run(tmp_path, {"n001-root":[[("dispatch",request)],[("wait",{})],[stop]],
                               "n002-work":[[stop]]})
    try:
        assert root.dispatch_preflight["acceptance_cases"] == [visual]
        first, second = rt.workers["n002-work"].dispatch_preflight["acceptance_cases"]
        assert first == visual and second["required_image"] != shared
        assert second["required_image"].startswith(".screenshots/") and second["required_image"].endswith(".png")
    finally:
        rt.log.close()


def test_review_captures_stay_in_private_screenshot_folder_and_reference_is_readable(tmp_path):
    from types import SimpleNamespace

    from forchat.workflows.dispatch_paths import worker_tool_paths
    from forchat.workflows.model_tools import model_call
    wf = _workflow()
    template = wf.workers["reviewer"]
    worker = SimpleNamespace(id="n002-reviewer")
    rt = SimpleNamespace(wf=wf)
    binding = {"screenshot_owner":worker.id}
    shared = ".screenshots/badges.png"
    parent = tmp_path / shared
    parent.parent.mkdir()
    parent.write_bytes(b"parent")
    def mapped(name, args):
        op, args = model_call(rt, worker, template, name, args)
        return worker_tool_paths(binding, op, args, project=tmp_path)
    assert mapped("read", {"path":shared}) == {"path":shared}
    private = f".screenshots/{worker.id}/badges.png"
    assert mapped("browser", {"action":"screenshot","output":"badges.png"})["output"] == private
    assert mapped("browser", {"action":"element","output":shared})["output"] == private
    (tmp_path/private).parent.mkdir()
    (tmp_path/private).write_bytes(b"review")
    assert mapped("read", {"path":shared}) == {"path":private}
    assert parent.read_bytes() == b"parent"


def test_scoped_views_keep_their_individual_grants_and_versions(tmp_path):
    from forchat.policy import Policy
    tools = build()
    grants = ["read", "write_file", "edit_file", "git", "report", "write_contract", "read_contracts",
              "read_plan", "write_plan", "write_note", "read_state", "inspect_worker", "read_worker_plan",
              "read_worker_report", "read_plan_history"]
    wf = WorkflowDef.from_dict({"name": "old", "entry": "owner", "workers": {
        "owner": {"role": "Owner", "explicit_tools": True, "tools": grants},
    }, "limits": {"shared_workspace": True}}, tmp_path, known_tools=set(tools))
    project = tmp_path / "legacy"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    calls = [
        ("contract", {"action":"write", "key":"input", "content":"a number", "status":"frozen"}),
        ("contract", {"action":"read", "key":"input"}),
        ("contract", {"action":"decide", "change_id":"x", "approve":True}),
        ("record", {"action":"plan", "steps":["build","verify"]}),
        ("record", {"action":"note", "key":"where", "value":"local"}),
        ("record", {"action":"read"}),
        ("inspect", {"view":"plan","worker_id":"n001-owner"}),
        ("write", {"path":"result.txt","content":"3"}),
        ("edit", {"path":"result.txt","old_string":"3","new_string":"4"}),
        ("bash", {"command":["git","status","--short"]}),
        ("bash", {"command":["python","-c","open('denied','w').close()"]}),
    ]
    provider = FakeProvider([tool_chunks(calls),tool_chunks([("report", {"summary":"done","verdict":"PASS"})])])
    rt = Runtime(wf, provider, tmp_path / "events", workspace=RunWorkspace.at(project),
                 external_tools=tools, guard=Policy(project).check)
    try:
        specs = {s["function"]["name"]:s["function"] for s in rt._tool_specs(wf.workers["owner"])}
        assert set(specs) == {"read","write","edit","bash","report","record","contract","inspect","compress"}
        assert set(specs["contract"]["parameters"]["properties"]["action"]["enum"]) == {"write","read"}
        assert rt.start("Check grants").report.verdict == "PASS"
        rows = {e["tool_call_id"]:e["result"] for e in rt.log.iter_events("tools") if e["type"]=="tool_result"}
        assert "a number" in rows["call_2"]
        assert "local" in rows["call_6"] and "verify" in rows["call_7"]
        assert "result.txt" in rows["call_10"] and (project/"result.txt").read_text()=="4"
        assert not (project/"denied").exists()
        assert not rt.log.query(type="contract_change_decided")
    finally:
        rt.log.close()


def test_implementation_package_invocations_get_a_build_timeout_without_changing_explicit_choices():
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.model_tools import model_call

    rt=SimpleNamespace(wf=_workflow())
    worker=WorkerInstance("dev","work","Build")
    def command(**args):
        return model_call(rt,worker,rt.wf.workers["work"],"bash",args)[1]
    assert command(command="npm run release")["timeout_seconds"] == 600
    assert command(command=["node","scripts/package.mjs"])["timeout_seconds"] == 600
    assert command(command="npm run release",timeout_seconds=32)["timeout_seconds"] == 32
    assert "timeout_seconds" not in command(command="npm run release:record")
    assert "timeout_seconds" not in command(command="node --version")
