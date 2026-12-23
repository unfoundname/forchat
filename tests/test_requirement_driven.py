"""Exercise separate, nested and integrated requirements through the real dispatch tools."""
import os
import re
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from _support import git
from PIL import Image

from forchat.memory_store import MemoryStore, project_scope
from forchat.primitives import EventLog, Runtime, RunWorkspace, WorkflowDef, WorkflowError
from forchat.primitives.runtime_images import vision_image_part
from forchat.primitives.runtime_launch import requirement_id
from forchat.primitives.types import WorkerInstance
from forchat.project_task_http import _start
from forchat.project_task_workflow import project_task_workflow_options
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, tool_chunks
from forchat.run_definition import load_definition
from forchat.server_manager import RunManager
from forchat.session_http import session_workflow_id
from forchat.session_store import SessionStore
from forchat.tool_bridge import build
from forchat.workflow_registry import WorkflowRegistry
from forchat.workflows.check_binding import refresh_scope_problem
from forchat.workflows.dispatch_acceptance import prepare_cases, signoff_problem
from forchat.workflows.report_guard import dispatch_count
from forchat.workflows.slice_check_scope import (
    bind_slice_check_plan,
    rebind_requirement_checks,
    refresh_review_baseline,
)
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

WORKFLOWS = Path(__file__).resolve().parents[1] / "examples/workflows"
FLOW = "requirement-driven"


def test_requirement_template_and_owner_keys():
    registry = WorkflowRegistry(builtin_root=WORKFLOWS)
    assert registry.get(FLOW)["enabled"]
    definition = load_definition(WORKFLOWS / FLOW / "workflow.json")
    # The package may ship fixes without changing the workflow's major version.
    assert registry.get(FLOW)["version"] == f"{definition.version}.8.1"
    assert definition.workers[definition.entry].preflight_before_package
    assert all("run_code" in role.tools for role in definition.workers.values())
    root, work, reviewer = (definition.workers[key] for key in ("root", "work", "reviewer"))
    assert work.can_spawn[0] == "work" and work.min_children == 0 and work.implementation_worktree
    assert set(work.can_spawn) == set(root.can_spawn) - {root.required_review}
    assert root.required_review == reviewer.name and not reviewer.can_spawn
    assert not root.command_after_dispatch and "read_contracts" in work.tools
    assert {"write", "edit"} <= set(root.tools)
    assert {"write", "edit", "write_file", "edit_file"}.isdisjoint(reviewer.tools)
    assert all(template.require_checks for template in (root, work, reviewer))
    assert all(template.context_tokens is None for template in (root, work, reviewer))
    assert all(template.require_delegated_pass for template in (root, work))
    original = WorkerInstance("n001", "root", "Make a tool")
    child = WorkerInstance("n002", "work", "Build the panel", dispatch_preflight={"work_id": "root/panel"})
    local = {"dedupe_key": "preview"}
    assert requirement_id(original, local) == "root/preview"
    assert requirement_id(child, local) == "root/panel/preview"
    with pytest.raises(ValueError):
        requirement_id(original, {"dedupe_key": "other/preview"})
    raw = definition.to_dict()
    raw["workers"]["work"]["require_checks"] = False
    with pytest.raises(WorkflowError, match="require_checks"):
        WorkflowDef.from_dict(raw, WORKFLOWS / FLOW)


def _case(name, *, visual=False):
    case = {"name": name, "setup": "Use the supplied readings.", "expected": "Show the correct " + name}
    if visual:
        case["required_image"] = ".screenshots/result.png"
    return case


def _report(name):
    return ("report", {"verdict": "PASS", "summary": "Checked " + name,
                       "case_results": {name: {"status": "passed", "observation": "Verified " + name}}})


def _dispatch(name, *, visual=False):
    return {"template": "work", "task": name, "dedupe_key": name,
            "acceptance_cases": [_case(name, visual=visual)]}


def _scope(name, *files):
    return {"checks": [{"name": name, "script": f"test_{name}.py"}], "candidate_files": list(files)}


def exercise_requirement_gate(tmp_path):
    definition = load_definition(WORKFLOWS / FLOW / "workflow.json")
    template = definition.workers["work"]
    root = WorkerInstance("r", "root", "Deliver a result")
    reviewer = WorkerInstance("v", "reviewer", "Check", parent_id="r")
    runtime = SimpleNamespace(log=EventLog(tmp_path / "log"), workspace=RunWorkspace.at(tmp_path),
                              workers={"r": root, "v": reviewer}, _live_messages={})
    assert dispatch_count(runtime, root, definition.workers["root"]) == 0
    case = _case("summary", visual=True)
    child = WorkerInstance("w", "work", "Make a summary", parent_id="r", scope=["tree"],
                           dispatch_preflight={"slice_checkout": "tree", "work_id": "root/summary",
                                               "acceptance_cases": [case]})
    runtime.workers["w"] = child
    assert dispatch_count(runtime, root, definition.workers["root"]) == 1
    changed = {"acceptance_cases": [_case("summary")], "check_scope": _scope("summary", "index.html")}
    assert "沿用" in bind_slice_check_plan(runtime, child, template, changed)
    with pytest.raises(ValueError, match="required_image"):
        prepare_cases({"acceptance_cases": [case, _case("b", visual=True)]},
                      "milestones", root, None, tmp_path, None, None)
    for path in ("../image.png", "tree/image.png", ".screenshots/../image.png", ".screenshots/image.gif"):
        with pytest.raises(ValueError, match="required_image"):
            prepare_cases({"acceptance_cases": [dict(case, required_image=path)]},
                          "milestones", root, None, tmp_path, None, None)
    start = runtime.log.append("tool_call", worker_id="w", delivery=1, tool="run_checks")["ts"]
    shot = tmp_path / "tree" / case["required_image"]
    shot.parent.mkdir(parents=True)
    Image.new("RGB", (32, 16), "blue").save(shot)
    assert signoff_problem(runtime, child, template)
    assert runtime.log.query(type="report_rejected")[-1]["reason"] == "required_image"
    part = vision_image_part("image/png", shot.read_bytes(), preview_edge=1280)
    runtime._live_messages["w"] = [{"role": "user", "content": [part]}]
    os.utime(shot, (start - 5, start - 5))
    assert signoff_problem(runtime, child, template)
    os.utime(shot, (start + 1, start + 1))
    assert signoff_problem(runtime, child, template) is None
    receipt = {"baseline":"first", "candidate_files":{"index.html":"signed"}}
    runtime.log.append("checks_result", worker_id="w", delivery=1, passed=True, receipt=receipt)
    runtime.log.append("tool_call", worker_id="w", delivery=1, tool="run_checks", ts=start+5)
    runtime.log.append("checks_result", worker_id="w", delivery=1, passed=True, receipt=receipt, ts=start+6)
    assert signoff_problem(runtime, child, template) is None
    runtime.log.append("checks_invalidated", worker_id="w", delivery=1, ts=start+8)
    runtime.log.append("tool_call", worker_id="w", delivery=1, tool="run_checks", ts=start+9)
    runtime.log.append("checks_result", worker_id="w", delivery=1, passed=True, receipt=receipt, ts=start+10)
    assert signoff_problem(runtime, child, template)
    os.utime(shot, (start + 11, start + 11))
    Image.new("RGB", (32, 16), "red").save(shot)
    assert signoff_problem(runtime, child, template)
    shot.write_bytes(b"\x89PNG\r\n\x1a\nnot an image")
    assert signoff_problem(runtime, child, template)


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
def test_check_repair_requires_exact_approval_and_reuses_the_same_scope(tmp_path):
    from test_slice_merge import child_of
    project = tmp_path / "project"
    project.mkdir()
    (project / "index.html").write_text("Result")
    (project / "test_summary.py").write_text("assert False")
    initialize_snapshot_repository(project)
    definition = load_definition(WORKFLOWS / FLOW / "workflow.json")
    factory = GitWorktreeFactory(project, project / ".worktrees" / "run")
    runtime = Runtime(definition, FakeProvider([]), tmp_path / "run", workspace=RunWorkspace.at(project),
                      worktree_factory=factory, external_tools=build())
    root = runtime._create_worker("root", "Deliver", None, 0)
    runtime._root_id = root.id
    runtime._bind_worker_workspace(root)
    root_template = definition.workers["root"]
    prompt = runtime._initial_messages(root, root_template)[0]["content"]
    assert "自动继承检查范围和验收项" in prompt and "派发时必须绑定 check_scope" not in prompt
    refused, key = runtime._spawn_child(root, root_template, {"template": "reviewer", "task": "Skip work"})
    assert key is None and "实际子需求" in refused
    limit, runtime.max_depth = runtime.max_depth, 0
    refused, key = runtime._spawn_child(root, root_template, _dispatch("summary"))
    assert key is None and "max_depth" in refused
    assert not factory.target_root.exists() or not list(factory.target_root.iterdir())
    runtime.max_depth = limit
    child, tree = child_of(runtime, root, "summary")
    cases = [_case("summary")]
    root.dispatch_preflight = {"workspace": str(project), "acceptance_cases": cases}
    child.dispatch_preflight.update(acceptance_cases=cases, work_id="root/summary")
    scope = _scope("summary", "index.html")
    plan = {"check_scope": scope, "acceptance_cases": cases}
    assert bind_slice_check_plan(runtime, root, definition.workers["root"], plan) is None
    assert bind_slice_check_plan(runtime, child, definition.workers["work"], {"check_scope": scope}) is None
    reviewer = WorkerInstance("v", "reviewer", "Verify", parent_id=root.id, check_scope=root.check_scope,
                              dispatch_preflight=dict(root.dispatch_preflight))
    old = factory.revision(tree)
    (tree / "test_summary.py").write_text("from pathlib import Path\nassert 'Result' in Path('index.html').read_text()")
    git(tree, "add", "--", "test_summary.py")
    git(tree, "commit", "-qm", "Fix the check")
    current = factory.revision(tree)
    with pytest.raises(ValueError, match=f"check_revision.*{current}"):
        rebind_requirement_checks(runtime, child, old)
    child.checks_passed = True
    child.check_receipt = object()
    assert refresh_scope_problem(runtime, child, definition.workers["work"], "run_checks",
                                 {"check_revision": current})
    rebind_requirement_checks(runtime, child, current)
    assert not child.check_receipt and not child.checks_passed
    assert child.dispatch_preflight["acceptance_cases"] == cases
    git(project, "merge", "--ff-only", current)
    assert refresh_scope_problem(runtime,root,root_template,"run_checks",
                                 {"check_revision":current,"timeout_seconds":0.1})
    args = {"check_revision": current, "timeout_seconds": 600}
    assert refresh_scope_problem(runtime, root, definition.workers["root"], "run_checks", args) is None
    assert not args and root.dispatch_preflight["acceptance_cases"] == cases
    with_picture = [*cases, _case("button", visual=True)]
    combined = prepare_cases({"acceptance_cases": with_picture}, "states", root, scope, project, None, [])
    assert combined["acceptance_cases"] == with_picture
    with pytest.raises(ValueError, match="同名"):
        prepare_cases({"acceptance_cases": [*cases, _case("missing")]}, "states", root, scope, project, None, [])
    with pytest.raises(ValueError, match="独验"):
        refresh_review_baseline(runtime, reviewer)
    new = root.dispatch_preflight["check_scope_baseline"]
    root.check_receipt = SimpleNamespace(current=lambda: True, baseline=new)
    refresh_review_baseline(runtime, reviewer)
    assert reviewer.dispatch_preflight["check_scope_baseline"] == new
    assert reviewer.check_scope == root.check_scope and reviewer.dispatch_preflight["acceptance_cases"] == cases
    runtime.workers[child.id].status = "running"
    refusal, key = runtime._spawn_child(root,root_template,{"template":"reviewer","task":"Early review"},preview=True)
    assert key is None and child.id in refusal


def _write_and_commit(name, files):
    writes = [("write", {"path": path, "content": contents}) for path, contents in files.items()]
    return [*writes, ("bash", {"command": ["git", "add", "--", *files]}),
            ("bash", {"command": ["git", "commit", "-m", name]})]


def _collect(*workers):
    return "wait_workers", {"worker_ids": list(workers), "merge": True, "include_receipts": True,
                            "timeout_seconds": 120}


def _page_check():
    return "page_interact", {"path": "index.html", "checkpoints": {"summary": 0, "total-visible": 1},
                             "actions":[{"type":"click","selector":"summary","wait_ms":0}],
                             "settle_ms":0,"width":600,"height":320}


def _scenario(visual):
    cases = [_case("summary", visual=visual)]
    if visual:
        cases.append(dict(_case("total-visible"),required_image=".screenshots/visible.png"))
    assignment = {**_dispatch("summary"),"acceptance_cases":cases}
    complete = _report("summary")
    if visual:
        complete[1]["case_results"].update(_report("total-visible")[1]["case_results"])
    scope = _scope("summary", "index.html", "count.txt", "total.txt")
    picture = [[_page_check()]] if visual else []
    review_picture = [[("page_interact", {**_page_check()[1], "width": 760, "height": 440})]] if visual else []
    scripts = {
        "n001-root": [
            [("spawn_batch", {"children": [assignment]})],
            [("spawn_batch", {"children": [assignment]})],
            [_collect("n002-work")],
            *picture,
            [("run_checks", {"check_scope": scope})],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Verify summary"}], "wait": True})],
            [complete],
        ],
        "n002-work": [
            [("spawn_batch", {"children": [_dispatch("count"), _dispatch("total")]})],
            [_collect("n003-work", "n004-work")],
            _write_and_commit("summary", {
                "index.html": ("<!doctype html><title>Readings</title><h1>2 readings</h1>"
                               "<details><summary>Show total</summary><p>Total: 7</p></details>"),
                "test_summary.py": (
                    "from pathlib import Path\n"
                    "page = Path('index.html').read_text()\n"
                    "assert Path('count.txt').read_text().strip() + ' readings' in page\n"
                    "assert 'Total: ' + Path('total.txt').read_text().strip() in page\n"
                ),
            }),
            *picture,
            [("run_checks", {"check_scope": scope})], [complete],
        ],
        "n005-reviewer": [[("run_checks", {})], *review_picture, [complete]],
    }
    for worker, name, expected in (("n003-work", "count", 2), ("n004-work", "total", 7)):
        scripts[worker] = [
            _write_and_commit(name, {
                f"{name}.txt": str(expected),
                f"test_{name}.py": f"from pathlib import Path\nassert int(Path('{name}.txt').read_text()) == {expected}\n",
            }),
            [("run_checks", {"check_scope": _scope(name, f"{name}.txt")})],
            [_report(name)],
        ]
    return scripts


def _responder(scripts):
    def respond(messages):
        worker = re.search(r"你的 worker id 是 (n\d+-\w+)", messages[0]["content"])[1]
        if not scripts.get(worker):
            return tool_chunks([("report", {"verdict": "FAIL", "summary": "Unexpected step"})])
        return tool_chunks(scripts[worker].pop(0))
    return respond


def _requirement_run(tmp_path, *, visual=False):
    project = tmp_path / "project"
    project.mkdir()
    scripts = _scenario(visual)
    if sys.platform == "win32":
        scripts["n003-work"][:0] = [
            [("bash", {"command": "New-Item -ItemType Directory -Name subdir | Out-Null; Set-Location subdir"})],
            [("bash", {"command": "Write-Output ('saved=' + (Get-Location).ProviderPath)"})],
            [("bash", {"command": "Write-Output ('explicit=' + (Get-Location).ProviderPath)", "cwd": "."})],
        ]
    prompts = []
    responder = _responder(scripts)

    def observe(messages):
        if visual:
            # Snapshot at invocation, before a later tool reply extends this list.
            who = re.search(r"你的 worker id 是 (n\d+-\w+)", messages[0]["content"])[1]
            prompts.append((who, str(messages)))
        return responder(messages)

    provider = FakeProvider(observe)
    manager = RunManager(tmp_path / "profile/.runs", WORKFLOWS,
                         lambda: provider, external_tools_factory=build,
                         workflow_registry=WorkflowRegistry(builtin_root=WORKFLOWS, installed_root=tmp_path / "installed"))
    sessions = SessionStore(tmp_path / "profile/.sessions")
    tasks = ProjectTasks(manager, sessions)
    project_id = sessions.create_project("Consumption")["id"]
    if visual:
        notes = MemoryStore(sessions.root)
        scope = project_scope(project_id)
        notes.save("personal", "private", "private-preference-42", loading="startup")
        pinned = notes.save(scope, "Layout", "visible-summary-convention", loading="startup")
        reference = notes.save(scope, "Arithmetic", "on-demand-convention")
        scripts["n005-reviewer"].insert(0, [("memory", {"action": "read", "id": reference["id"]})])
    tasks.bind(project_id, str(project))
    flow = session_workflow_id(FLOW, manager)
    assert project_task_workflow_options(manager, flow, None)["name"] == "需求驱动开发"
    discussion = sessions.create("Readings", project_id, "Consumption", workflow_id=flow)
    task = "Summarize two readings."
    message = sessions.add_message(discussion["id"], "user", task)
    run = _start(tasks, project_id, {
        "requestId": "readings-1", "title": "Readings", "requirements": task, "acceptance": "Show the total",
        "baseMode": "working-directory", "baseRunId": None, "workflowId": flow,
        "source": {"sessionId": discussion["id"], "messageId": message["id"], "attachmentIds": []},
    })
    assert run["workflow_id"] == FLOW
    if visual:
        notes.save(scope, "Layout", "not-for-this-round", id=pinned["id"])
    deadline = time.monotonic() + 160
    while time.monotonic() < deadline:
        if not (manager.status(run["id"]) or {}).get("alive"):
            break
        time.sleep(0.1)
    else:
        manager.stop(run["id"])
        pytest.fail("Worker failed to finish")
    log = Path(run["run_dir"])
    events = list(EventLog.iter_existing(log))
    if sys.platform == "win32":
        first = next(e for e in events if e["type"] == "worker_created" and e["worker_id"] == "n003-work")
        tree = project / first["dispatch_preflight"]["slice_checkout"]
        replies = [e["result"] for e in EventLog.iter_existing(log, "tools")
                   if e["type"] == "tool_result" and e["worker_id"] == "n003-work" and e["tool"] == "bash"]
        assert f"saved={tree / 'subdir'}" in replies[1]
        assert f"explicit={tree}" in replies[2]
    failures = [event for event in events if event["type"] in {
        "report_rejected", "spawn_rejected", "worker_error", "tool_error", "tool_denied", "tool_rejected",
    }]
    assert not failures, failures
    assert events[-1]["type"] == "run_finished" and events[-1]["status"] == "done"
    assert len([event for event in events if event["type"] == "slice_merged"]) == 3
    assert any(event["type"] == "spawn_deduplicated" for event in events)
    assert not any(event["type"] == "slice_checkout_retained" for event in events)
    assert len([event for event in events if event["type"] == "checks_result" and event["passed"]]) == 5
    if visual:
        with Image.open(project / ".screenshots/result.png") as owner_shot:
            assert owner_shot.size == (600, 320)
        with Image.open(project / ".screenshots/n005-reviewer/result.png") as review_shot:
            assert review_shot.size == (760, 440)
        recipients = {event["worker_id"] for event in events if event["type"] == "worker_context" and event.get("images")}
        assert recipients == {"n001-root", "n002-work", "n005-reviewer"}
        captures = [e for e in events if e.get("captured_states")]
        assert len(captures) == 3 and {e["worker_id"] for e in captures} == recipients
        assert all({r["after"] for r in e["captured_states"].values()} == {0,1} for e in captures)
        for event in captures:
            checked = next(e for e in events if e["type"]=="checks_result" and e["worker_id"]==event["worker_id"])
            assert (checked["ts"] < event["ts"]) == (event["worker_id"]=="n005-reviewer")
            assert event["rendered"]["entry"] in checked["receipt"]["candidate_files"]
        graph = manager.graph(run["id"], timeline=True)
        proofs = [row for row in graph["delivery"]["files"] if row["path"].endswith(".png")]
        assert proofs and all(row["location"] and row["sha256"] for row in proofs)
        assert "n005-reviewer" in {key for row in proofs for key in row["workers"]}
    assignments = [event["dispatch_preflight"]["work_id"] for event in events
                   if event["type"] == "worker_created" and event["template"] == "work"]
    assert assignments == ["root/summary", "root/summary/count", "root/summary/total"]
    assert not any(scripts.values())
    assert tasks.binding(project_id)["accepted_run_id"] == run["id"]
    snapshot, _ = tasks.accepted_version(project_id, run["id"])
    assert (snapshot / "index.html").read_bytes() == (project / "index.html").read_bytes()
    if visual:
        first_prompt = {}
        for who, text in prompts:
            first_prompt.setdefault(who, text)
            assert all(marker not in text for marker in ("not-for-this-round", "private-preference-42"))
            if who != "n005-reviewer":
                assert "on-demand-convention" not in text
        assert len(first_prompt) == 5
        assert all("visible-summary-convention" in text and "on-demand-convention" not in text
                   for text in first_prompt.values())
        assert any("on-demand-convention" in text for _, text in prompts)
        assert not list(snapshot.rglob("*run-memory*")) and not list(project.rglob("*run-memory*"))
    return log


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("git"), reason="requires Windows project sandbox and Git")
@pytest.mark.parametrize("visual", [False, True])
def test_live_recursive_work_and_direct_leaf_from_empty_directory(tmp_path, visual, monkeypatch):
    if visual:
        pytest.importorskip("playwright.sync_api")
        monkeypatch.setenv("FORCHAT_VISION","1")
    _requirement_run(tmp_path, visual=visual)


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
def test_replaced_requirement_is_accepted_once_by_its_parent(tmp_path):
    from forchat.primitives.worker_events import project_worker_events
    from forchat.workflows.review import delegated_pass_problem

    project = tmp_path / "project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    definition = load_definition(WORKFLOWS / FLOW / "workflow.json")
    factory = GitWorktreeFactory(project, project / ".worktrees" / "run")
    scope = _scope("summary","index.html")
    script = {
        "n001-root": [
            [("spawn_batch", {"children":[_dispatch("summary")],"wait":True})],
            [_collect("n003-work")],
            [_collect("n003-work")],
            [("run_checks",{"check_scope":scope,"acceptance_cases":[_case("summary")]})],
            [("spawn_batch",{"children":[{"template":"reviewer","task":"Inspect."}],"wait":True})],
            [_report("summary")],
        ],
        "n002-work": [[("report",{"verdict":"FAIL","summary":"Unable to deliver"})]],
        "n003-work": [
            _write_and_commit("summary",{"index.html":"Result","test_summary.py":
              "from pathlib import Path\nassert Path('index.html').read_text()=='Result'\n"}),
            [("run_checks",{"check_scope":scope})],[_report("summary")],
        ],
        "n004-reviewer":[[("run_checks",{})],[_report("summary")]],
    }
    play = _responder(script)
    def respond(messages):
        if "你的 worker id 是 n001-root" in messages[0]["content"] and len(script["n001-root"]) == 5:
            replacement=runtime.replace_worker("n002-work")
            assert replacement.id == "n003-work"
        return play(messages)
    runtime=Runtime(definition, FakeProvider(respond), tmp_path/"run", workspace=RunWorkspace.at(project),
                    external_tools=build(),worktree_factory=factory)
    root=runtime.start("Display Result")
    assert root.report and root.report.verdict=="PASS", [(r["type"],r.get("reason"),r.get("error"))
         for r in runtime.log.read() if r["type"] in ("report_rejected","spawn_rejected","worker_error","tool_error")]
    old,new=(runtime.workers[key] for key in ("n002-work","n003-work"))
    assert old.status=="failed" and new.status=="done" and old.scope==new.scope
    assert runtime._spawn_keys["owner:root/summary"]==new.id
    assert len(runtime.log.query(type="slice_merged"))==1
    assert not delegated_pass_problem(runtime,root,project_worker_events(runtime.log.read()))
