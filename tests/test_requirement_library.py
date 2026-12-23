"""V5 chooses specialists for outcomes; the roster alone must not create work."""
import json
import shutil

import pytest
from test_requirement_driven import FLOW, WORKFLOWS, _collect, _responder, _scenario
from test_requirement_plan import _workflow

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef, WorkflowError
from forchat.providers import FakeProvider
from forchat.tool_bridge import build, build_skill_loader
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def test_v5_offers_the_same_implementation_choices_at_each_level(tmp_path):
    wf = _workflow()
    rt = Runtime(wf, FakeProvider([]), tmp_path / "run", external_tools=build())
    try:
        choices = {"work", "page", "service", "test", "docs", "repair"}
        assert "build" not in wf.workers
        for role in ["root", *sorted(choices)]:
            options = choices | ({"reviewer"} if role == "root" else set())
            tpl = wf.workers[role]
            assert set(tpl.can_spawn) == options
            assert all(wf.workers[key].description.strip() for key in options)
            if role in choices:
                assert tpl.implementation_worktree and tpl.require_checks and tpl.require_delegated_pass
                assert tpl.min_children == 0 and set(tpl.tools) == set(wf.workers["work"].tools)
        page = wf.workers["page"]
        assert "frontend-design" in page.skills
        assert page.role != wf.workers["work"].role
        assert "整页" in page.description and "顶栏" in page.role
        assert not wf.workers["reviewer"].can_spawn
        assert rt.workers == {}
    finally:
        rt.log.close()


def test_default_pools_cannot_start_an_engineering_worker(tmp_path, monkeypatch):
    from test_requirement_driven import _dispatch
    from test_shared_task_board import _close, _invoke, _publisher, _runtime

    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    try:
        root = _publisher(rt)
        _invoke(rt, root, "dispatch", pool=["build"], children=[_dispatch("publish")], shared="contract")
        assert list(rt.workers) == [root.id]
        assert not rt.log.query(type="board_published")
        assert rt.wf.workers[root.template].required_review == "reviewer"
        review = rt.wf.workers["reviewer"]
        assert {"bash", "run_checks"} <= set(review.tools)
        assert review.require_checks and not review.can_spawn
        assert not {"write", "edit", "write_file", "edit_file"}.intersection(review.tools)
    finally:
        _close(rt)


def test_frozen_v5_can_resume_with_original_skills_even_if_the_live_library_breaks(tmp_path, monkeypatch):
    from forchat.run_definition import load_definition
    from forchat.run_skills import capture_skills, frozen_skill_loader, write_skill_snapshot
    wf = _workflow()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    source = snapshot / "workflow.json"
    source.write_text(json.dumps(wf.to_dict(), ensure_ascii=False), encoding="utf8")
    skills = capture_skills(wf, build_skill_loader())
    write_skill_snapshot(snapshot, skills)
    live = tmp_path / "library" / "frontend"
    live.mkdir(parents=True)
    (live / "worker.json").write_text('{"capability":{"tools":["write"]}}', encoding="utf8")
    monkeypatch.setenv("FORCHAT_WORKERS", str(live.parent))
    with pytest.raises(WorkflowError, match="capability"):
        _workflow()
    monkeypatch.setenv("FORCHAT_SKILLS", str(tmp_path / "no-skills"))
    resumed = load_definition(source, run_snapshot=True)
    assert resumed.to_dict() == wf.to_dict()
    assert frozen_skill_loader(snapshot, None)("frontend-design") == skills["frontend-design"]["body"]


def test_specialist_keeps_shared_skills_and_rejects_bad_library_references():
    from forchat.primitives.worker_catalog import load_worker_catalog
    catalog = load_worker_catalog()
    raw = json.loads((WORKFLOWS / FLOW / "workflow.json").read_bytes())
    nodes = raw["workers"]
    nodes["work"]["skills"] = ["integration-acceptance"]
    raw["workers"] = {k:nodes[k] for k in reversed(nodes)}

    def compile_flow():
        return WorkflowDef.from_dict(raw, WORKFLOWS / FLOW, known_tools=set(build()), worker_catalog=catalog)

    wf = compile_flow()
    assert wf.workers["page"].skills == ["integration-acceptance", "frontend-design"]
    assert wf.workers["service"].skills == ["integration-acceptance"]
    nodes["page"]["use"] = "ui_page_lead"
    with pytest.raises(WorkflowError, match="capability"):
        compile_flow()
    nodes["page"]["use"] = "frontend"
    nodes["work"]["skills"] = [{"name": "invalid"}]
    with pytest.raises(WorkflowError, match="skills"):
        compile_flow()
    nodes["work"]["skills"] = []
    catalog.get("frontend")["capability"]["can_spawn"] = ["reviewer"]
    with pytest.raises(WorkflowError, match="capability"):
        compile_flow()


def test_worker_library_lists_full_catalog_and_exposes_only_active_specialist_grants(tmp_path, monkeypatch):
    from test_workflow_desktop import lab_server, request

    from forchat.primitives.worker_catalog import load_worker_catalog
    with lab_server(tmp_path, lambda *a, **kw: FakeProvider([]), monkeypatch) as origin:
        rows = request(origin, "/workflows/reusable-workers")["workers"]
        catalog = {r["name"]: r for r in rows}
        assert set(catalog) == set(load_worker_catalog().names())
        assert all(r["description"].strip() for r in rows)
        assert all("你是" not in r["description"] for r in rows)
        assert catalog["doc_editor"]["mcp_tools"] and "MCP" in catalog["doc_editor"]["description"]
        assert not catalog["frontend"]["mcp_tools"]
        assert all(t.startswith("mcp__") for t in catalog["doc_editor"]["mcp_tools"])
        assert "整页" in catalog["frontend"]["capability"]["description"]
        assert not catalog["ui_page_lead"]["standalone"]
        assert not catalog["ui_page_lead"].get("capability")
        assert "false-acceptance" in catalog["reviewer"]["cases"]
        node = request(origin, f"/workflows/{FLOW}/nodes/page")
        assert "整页" in node["effective"]["description"]
        assert node["raw"] == {"specialize": "work", "use": "frontend"}
        assert "tools" not in node["inherited"] and "git" not in node["modelTools"]
        assert "frontend-design" in node["skillDocuments"]
        frozen = request(origin, f"/workflows/{FLOW}/definition")
        restored = WorkflowDef.from_dict(frozen, tmp_path, known_tools=set(build()))
        assert restored.workers["page"].role == node["effective"]["role"]
        assert restored.workers["page"].can_spawn == node["effective"]["can_spawn"]
        assert "specialize" not in frozen["workers"]["page"]
        assert all(not t.startswith("mcp__") for t in frozen["workers"]["docs"]["tools"])


def test_coordinator_sees_a_scoped_menu_not_the_unrestricted_catalog(tmp_path):
    from forchat.providers import tool_chunks
    seen = []
    raw = _workflow().to_dict()
    raw["workers"]["root"]["can_spawn"] = ["work", "docs", "reviewer"]
    wf = WorkflowDef.from_dict(raw, tmp_path, known_tools=set(build()))
    class Capture(FakeProvider):
        def stream(self, model, messages, tools=None):
            seen.append((messages[0]["content"], tools))
            return super().stream(model, messages, tools)

    rt = Runtime(wf, Capture([tool_chunks([("report", {"summary":"probe", "verdict":"FAIL"})])]),
                 tmp_path / "run", external_tools=build())
    try:
        rt.start("Describe an improvement")
        prompt, tools = seen[0]
        assert "只填 task 和 acceptance_cases" not in prompt
        assert wf.workers["docs"].description in prompt
        assert wf.workers["page"].description not in prompt
        assert "frontend-design" not in prompt
        dispatch = next(s["function"] for s in tools if s["function"]["name"] == "dispatch")
        item = dispatch["parameters"]["properties"]["children"]["items"]
        assert item["properties"]["template"]["enum"] == ["work","docs","reviewer"]
    finally:
        rt.log.close()


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
def test_readonly_mode_does_not_open_new_work_when_the_requested_specialty_changes(tmp_path):
    from test_candidate_verification import CHECK, DONE, SEED, _request, _start
    from test_requirement_coordinator import _run
    prompts = []
    rt, root = _run(tmp_path, {
        "n001-root":[
            [_start(_request(), {**_request("Look again"), "template":"service"})],
            [("dispatch", {"children":[{**_request("Check with a different specialist"), "template":"test"}]})],
            [CHECK], [("wait", {"until":"all"})], [DONE],
        ],
        "n002-work":[[CHECK], [DONE]],
        "n003-reviewer":[[("run_checks", {})], [DONE]],
    }, seed=SEED, before_turn=prompts.append)
    try:
        assert root.report.verdict == "PASS"
        assert list(rt.workers) == ["n001-root", "n002-work", "n003-reviewer"]
        assert any(e.get("existing") == "n002-work" for e in rt.log.query(type="spawn_deduplicated"))
        assert all("本层实现模板" not in p for p in prompts if "你的 worker id 是 n002-work" in p)
        assert not rt.log.query(type="slice_merged")
    finally:
        rt.log.close()


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
def test_same_need_keeps_original_owner_even_when_dispatched_again_with_a_different_specialty(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _scope, _write_and_commit
    goal = {"task":"Ship a short import guide", "acceptance_cases":["guide"]}
    scope = _scope("guide", "guide.md")
    done = _report("guide")
    rt, root = _run(tmp_path, {
        "n001-root":[
            [("dispatch", {"children":[{**goal, "template":"docs"}], "wait":True})],
            [("wait", {"worker_ids":["n002-docs"],"until":"all"})],
            [("dispatch", {"children":[{**goal, "template":"work"}]})],
            [("run_checks", {"check_scope":scope})],
            [("dispatch", {"children":[{"template":"reviewer","task":"Check the guide"}], "wait":True})],
            [done],
        ],
        "n002-docs":[
            _write_and_commit("guide", {"guide.md":"Run import", "test_guide.py":
                "from pathlib import Path\nassert 'Run import' in Path('guide.md').read_text()"}),
            [("run_checks",scope)], [done]],
        "n003-reviewer":[[("run_checks",{})],[done]],
    })
    try:
        assert list(rt.workers) == ["n001-root","n002-docs","n003-reviewer"]
        assert root.report.verdict=="PASS"
        assert any(e.get("existing")=="n002-docs" for e in rt.log.query(type="spawn_deduplicated"))
        assert not rt.log.query(type="spawn_rejected")
        calls = [e for e in rt.log.iter_events("tools") if e.get("tool")=="dispatch" and e["type"]=="tool_result"]
        assert calls[1]["tool_execution"]=="ok" and "沿用原实例" in calls[1]["result"]
    finally:
        rt.log.close()


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
@pytest.mark.parametrize("scoped", [False, True])
def test_runtime_respects_different_choices_by_parent_and_child_and_reviews_the_merge(tmp_path, scoped):
    wf = _workflow()
    if scoped:
        raw = wf.to_dict()
        raw["limits"]["max_depth"] = 2
        raw["workers"]["page"]["can_spawn"] = ["work", "service"]
        wf = WorkflowDef.from_dict(raw, tmp_path, known_tools=set(build()))
    project = tmp_path / "project"
    project.mkdir()
    initialize_snapshot_repository(project, empty=True)
    # Vary the provider's decisions, keeping the same aggregate requirement as the generic test.
    scripts = _scenario(False)
    batch = scripts["n001-root"]
    batch[:3] = [
        [("dispatch", {"children":[{"template":"page","task":"Deliver summary","acceptance_cases":["summary"]}]})],
        [_collect("n002-page")],
    ]
    page = scripts["n002-page"] = scripts.pop("n002-work")
    page[:2] = [
        [("dispatch", {"children":[{"template":"service","task":"Provide count","acceptance_cases":["count"]},
                                   {"template":"work","task":"Total the readings","acceptance_cases":["total"]}]})],
        [_collect("n003-service", "n004-work")],
    ]
    scripts["n003-service"] = scripts.pop("n003-work")
    prompts = {}
    next_call = _responder(scripts)

    class Capture(FakeProvider):
        def stream(self, model, messages, tools=None):
            header = messages[0]["content"]
            wid = header.split("你的 worker id 是 ")[1].split("，")[0]
            prompts.setdefault(wid, (header, {t["function"]["name"]:t["function"] for t in tools}))
            return super().stream(model, messages, tools)

    rt = Runtime(wf, Capture(next_call), tmp_path / "events", external_tools=build(),
                 skill_loader=build_skill_loader(), workspace=RunWorkspace.at(project),
                 worktree_factory=GitWorktreeFactory(project, project / ".worktrees" / "test"))
    try:
        root = rt.start("Summarize the readings.")
        assert root.report.verdict == "PASS", root.report.summary
        assert not any(scripts.values())
        assert {w.id for w in rt.workers.values()} == set(scripts)
        assert (project / "count.txt").read_text() == "2" and (project / "total.txt").read_text() == "7"
        for wid in ["n001-root", "n002-page", "n003-service", "n004-work"]:
            header, tools = prompts[wid]
            assert ("## 技能：frontend-design" in header) == (wid == "n002-page")
            assert ("## 技能：integration-acceptance" in header) == (wid == "n003-service")
            if scoped and wid in ("n003-service", "n004-work"):
                assert "dispatch" not in tools and "本层实现模板" not in header
                continue
            item = tools["dispatch"]["parameters"]["properties"]["children"]["items"]
            assert set(item["properties"]) == {"template","task","acceptance_cases","recheck_of","dedupe_key","after","write_scopes"}
            assert item["required"] == ["task"]
            choices = item["properties"]["template"]["enum"]
            assert ("reviewer" in choices) == (wid == root.id)
            if scoped and wid == "n002-page":
                assert choices == ["work", "service"]
                assert wf.workers["docs"].description not in header
            for role in choices:
                assert wf.workers[role].description in header
            assert "frontend-design" in header
        assert "dispatch" not in prompts["n005-reviewer"][1]
        assert len({e["tools_sha256"] for e in rt.log.query(type="round_start", worker_id=root.id)}) == 1
    finally:
        rt.log.close()
