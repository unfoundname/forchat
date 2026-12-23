"""A worker reads and captures the very same page that it operated."""
import json

import pytest

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def test_foreign_page_is_marked_as_reference_without_breaking_image_delivery():
    from forchat.primitives.runtime_images import image_markers
    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.visual_evidence import explain_capture_source
    worker=WorkerInstance("n001-root","root","Verify the integrated page")
    marker="result.png @@IMAGE:result.png@@"
    result='{"screenshot":"result.png"}\n'+marker
    note=explain_capture_source(worker,result,{"rendered":{"files":{".worktrees/producer/view.html":"digest"}}})
    assert "delivery_commands" in json.loads(note.splitlines()[0])["reference_only"]
    assert image_markers("browser", note)==(marker,)
    assert explain_capture_source(worker,result,{"rendered":{"files":{"view.html":"digest"}}})==result


def test_worker_captures_last_frame_across_four_then_two_actions(tmp_path, monkeypatch):
    from hashlib import sha256
    from pathlib import Path

    from forchat.primitives.runtime_images import image_markers
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_VISION","1")
    external = build()
    flow = WorkflowDef.from_dict({
        "name":"frames","entry":"tester","limits":{"shared_workspace":True},
        "workers":{"tester":{"role":"Check the counter.", "explicit_tools": True, "tools":["browser","report"]}}
    }, tmp_path, known_tools=set(external))
    root = tmp_path / "project"
    root.mkdir()
    (root/"index.html").write_text(
        '<button onclick="this.textContent=Number(this.textContent)+1">0</button>'
        '<style>button {font-size:64px}</style>')
    click = {"type":"click","selector":"button","wait_ms":0}
    first = {"path":"index.html","actions":[click]*4,"width":640,"height":400,"settle_ms":0}
    second = {"actions":[click,{"type":"wait","ms":1}],"checkpoints":"after-click"}
    provider = FakeProvider([tool_chunks([("browser",first)]),tool_chunks([("browser",second)]),
                             tool_chunks([("report",{"verdict":"PASS","summary":"Done."})])])
    runtime = Runtime(flow,provider,tmp_path/"run",workspace=RunWorkspace.at(root),
                      external_tools=external,guard=Policy(root).check)
    try:
        runtime.start("Complete four actions and then two more.")
        rows = [e["result"] for e in runtime.log.iter_events("tools")
                if e.get("tool")=="browser" and e["type"]=="tool_result"]
        assert len(rows)==2 and all(row.startswith("{") for row in rows), rows
        a,b = [json.loads(row.splitlines()[0]) for row in rows]
        assert a["text"].strip()=="4" and b["text"].strip()=="5"
        assert b["checkpoints"][0]["after"] == 2
        assert a["sha256"] != b["sha256"]
        for row, frame in zip(rows, (a,b)):
            assert len(image_markers("browser",row)) == 1
            file = Path(frame["screenshot"])
            assert file.parent==root/".screenshots" and sha256(file.read_bytes()).hexdigest()==frame["sha256"]
        assert len(list((root/".screenshots").glob("*.png")))==2
    finally:
        runtime.log.close()


def test_merging_a_generated_page_identifies_the_preview_command_gap(tmp_path):
    from types import SimpleNamespace

    from test_requirement_plan import _workflow

    from forchat.primitives.types import WorkerInstance
    from forchat.workflows.visual_evidence import merged_preview_note
    parent=WorkerInstance("root","root","Review")
    child=WorkerInstance("work","work","Product",parent_id="root",dispatch_preflight={
        "work_id":"goal","slice_checkout":".worktrees/w","acceptance_cases":[{"name":"Open","required_image":".screenshots/one.png"}]})
    child.report=SimpleNamespace(delivery_commands=[])
    entry=".worktrees/w/out/index.html"
    log=SimpleNamespace(iter_events=lambda:iter([{"worker_id":"work","delivery":1,"type":"tool_result",
        "operation":"page_interact","captured_states":{".screenshots/one.png":{"sha256":"image"}},
        "rendered":{"entry":entry,"files":{entry:"digest"}}}]))
    runtime=SimpleNamespace(workspace=RunWorkspace.at(tmp_path),wf=_workflow(),log=log)
    assert "仅在子工作树" in merged_preview_note(runtime,parent,child)
    child.report.delivery_commands=[{"command":["python","entry.py"],"outputs":["out/index.html"]}]
    assert "执行交付命令生成 out/index.html" in merged_preview_note(runtime,parent,child)


def test_visual_mcp_lazily_uses_existing_grants_and_own_workspace(tmp_path):
    from PIL import Image
    external = build()
    workflow = WorkflowDef.from_dict({
        "name":"visual", "entry":"tester", "limits":{"shared_workspace":True},
        "workers":{"tester":{"role":"Check images.", "explicit_tools":True,
                             "tools":["image_validate","image_crop","report"]}},
    },tmp_path,known_tools=set(external))
    root=tmp_path/"project"
    root.mkdir()
    Image.new("RGB",(80,60),"green").save(root/"sample.png")
    mcp = "mcp__visual__analyze"
    provider=FakeProvider([tool_chunks([
        (mcp, {"action":"validate", "path":"sample.png","expected_width":80}),
        (mcp, {"action":"crop","path":"sample.png","x":0,"y":0,"width":40,"height":40,"output":"cut.png"}),
        (mcp, {"action":"palette","reference":"sample.png","candidate":"sample.png"}),
        (mcp, {"action":"crop","path":"sample.png","x":0,"y":0,"width":20,"height":20,"output":"../denied.png"}),
    ]),tool_chunks([("report",{"verdict":"PASS","summary":"Done"})])])
    rt=Runtime(workflow,provider,tmp_path/"run",workspace=RunWorkspace.at(root),
               external_tools=external,guard=Policy(root).check)
    try:
        schemas={s["function"]["name"]:s["function"] for s in rt._tool_specs(workflow.workers["tester"])}
        assert set(schemas)=={mcp,"report","compress"}
        assert set(schemas[mcp]["parameters"]["properties"]["action"]["enum"])=={"validate","crop"}
        assert rt.start("Inspect images").report.verdict=="PASS"
        rows=[r for r in rt.log.iter_events("tools") if r["type"]=="tool_result" and r["tool"]==mcp]
        assert "80" in rows[0]["result"] and not rows[0]["result"].startswith("错误")
        assert (root/"cut.png").is_file() and Image.open(root/"cut.png").size==(40,40)
        assert not (tmp_path/"denied.png").exists()
        assert all(r["result"].startswith("错误") for r in rows[2:])
    finally:
        rt.log.close()


def test_real_page_can_reload_and_navigate_within_its_origin(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_VISION", "1")
    workflow = WorkflowDef.from_dict({
        "name":"navigation","entry":"tester","limits":{"shared_workspace":True},
        "workers":{"tester":{"role":"Test.", "explicit_tools":True,
            "tools":["browser","report"]}}},tmp_path,known_tools=set(build()))
    root = tmp_path/"project"
    root.mkdir()
    (root/"index.html").write_text(
        '<header id="top">A</header><main>old</main>'
        '<script>const n=Number(localStorage.getItem("visits")||0)+1;localStorage.setItem("visits",n);'
        'document.querySelector("main").innerText="Visit "+n;</script>')
    sequence = [
        {"path":"index.html","wait_ms":0,"actions":[{"type":"reload","wait_ms":0}]},
        {"action":"interact","actions":[{"type":"goto","url":"/index.html?probe=1","wait_ms":0}]},
        {"action":"text","selectors":["header","main"]},
        {"action":"components","max_chars":900},
        {"action":"interact","actions":[{"type":"goto","url":"https://other.invalid/" }]},
        {"action":"text","selector":"main"},
        {"action":"text","selectors":["header","main"], "output":".screenshots/text.png"},
        {"action":"text","settle_ms":22,"wait_ms":2},
        {"action":"interact","include_fonts":True,"output":".screenshots/fonts.png"},
        {"action":"outline","max_chars":6000},
        {"action":"text","actions":[{"type":"reload","wait_ms":0}],"selectors":["header","main"]},
    ]
    provider = FakeProvider([tool_chunks([("browser", args)]) for args in sequence]+[
        tool_chunks([("report", {"summary":"Done", "verdict":"PASS"})])])
    rt = Runtime(workflow,provider,tmp_path/"run",workspace=RunWorkspace.at(root),
                 external_tools=build(),guard=Policy(root).check)
    try:
        rt.start("Measure reload and the allowed route.")
        rows = [e["result"] for e in rt.log.iter_events("tools") if e.get("tool")=="browser"
                and e["type"]=="tool_result"]
        assert "Visit 2" in rows[0] and "Visit 3" in rows[1]
        assert json.loads(rows[2])["text"].splitlines()==["A","Visit 3"]
        assert isinstance(json.loads(rows[3])["components"],list)
        assert rows[4].startswith("错误") and "同源" in rows[4]
        assert "Visit 3" in rows[5]
        assert json.loads(rows[6].splitlines()[0])["text"].splitlines()==["A","Visit 3"]
        assert (root/".screenshots/text.png").is_file()
        assert rows[7].startswith("错误") and "settle_ms" in rows[7]
        assert "CSS.getPlatformFontsForNode" in rows[8] and (root/".screenshots/fonts.png").is_file()
        assert "landmark:main" in json.loads(rows[9])["outline"]
        combined = json.loads(rows[10])
        assert combined["text"].splitlines()==["A","Visit 4"] and "screenshot" not in combined
    finally:
        rt.log.close()


def test_worker_retains_browser_across_turns_and_reloads_changed_sources(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_VISION", "1")
    external = build()
    workflow = WorkflowDef.from_dict({
        "name":"test", "entry":"tester", "limits":{"shared_workspace":True},
        "workers":{"tester":{"role":"Test this interface.", "explicit_tools":True,
                             "tools":["page_interact","page_layout","page_text","page_screenshot",
                                      "page_element_screenshot","page_outline","page_components","report"]}},
    },tmp_path,known_tools=set(external))
    root = tmp_path / "project"
    root.mkdir()
    source = root/"index.html"
    source.write_text('<main><button onclick="this.innerText=712">initial</button>'
                      '<span class="badge">Alice</span><span class="badge">Bo</span>'
                      '<nav><a href="#details">Details</a></nav><p>' + 'z'*920 + '</p></main>', encoding="utf8")
    sequence = [
        {"path":"index.html","settle_ms":0,"actions":[{"type":"click","selector":"button","wait_ms":0}]},
        {"action":"text"},
        {"action":"layout","selector":"button"},
        {"action":"element","selector":"button","hide":".badge","name":"06-nav-rail"},
        {"action":"screenshot","output":".screenshots/full.png","hide_scrollbars":True},
        {"action":"layout","selector":".badge"},
        {"action":"layout","selectors":["button",".badge"]},
        {"action":"outline"},
        {"action":"components","selector":".badge"},
        {"action":"layout","selectors":[".badge"],"include_fonts":True},
        {"action":"element","selector":".badge","include_fonts":True,"output":".screenshots/fonts.png"},
        {"action":"interact","selector":".badge","include_fonts":True,"output":".screenshots/sample.png"},
        {"action":"layout","selectors":["button",".badge"],"output":".screenshots/measure.png"},
        {"action":"text","selector":".badge","max_chars":800},
        {"action":"interact","actions":[],"max_chars":820,"include_navigation":True,
         "output":".screenshots/navigation.png"},
        {"text":"body", "settle_ms":0},
        {"action":"text","path":"index.html"},
    ]
    observed=[]
    def reply(messages):
        if len(sequence)==1:
            source.write_text("<main>new version</main>", encoding="utf8")
        if sequence:
            return tool_chunks([("browser",sequence.pop(0))])
        observed.extend(messages)
        return tool_chunks([("report", {"summary":"Done","verdict":"PASS"})])
    rt = Runtime(workflow, FakeProvider(reply), tmp_path/"run", workspace=RunWorkspace.at(root),
                 external_tools=external, guard=Policy(root).check)
    try:
        assert rt.start("Inspect states.").report.verdict == "PASS"
        rows = [r for r in rt.log.iter_events("tools") if r["type"]=="tool_result" and r["tool"]=="browser"]
        results = [r["result"] for r in rows]
        assert len(rows) == 17 and not any(t.startswith("错误") for t in results), [t[:160] for t in results if t.startswith("错误")]
        assert "712" in json.loads(results[-2])["text"]
        assert "712" in results[1] and "712" in results[2]
        assert "712" in results[4] and "new version" in results[-1]
        assert [node["text"] for node in json.loads(results[5])["nodes"]] == ["Alice", "Bo"]
        assert json.loads(results[6])["selector_match_count"] == 3
        assert [c["text"] for c in json.loads(results[8])["components"]] == ["Alice", "Bo"]
        assert json.loads(results[9])["selector_match_count"] == 2
        for result in results[9:12]:
            assert "CSS.getPlatformFontsForNode" in result
        assert json.loads(results[12].splitlines()[0])["selector_match_count"] == 3
        assert json.loads(results[13])["text"].splitlines()==["Alice","Bo"]
        current = json.loads(results[14].splitlines()[0])
        assert current["navigation"][0]["text"] == "Details"
        assert len(current["text"]) > 800 and "截断" in current["text"]
        assert (root/".screenshots"/"navigation.png").is_file()
        assert (root/".screenshots"/"06-nav-rail.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert all((root/".screenshots"/name).is_file() for name in ["fonts.png","sample.png","measure.png"])
        assert len(list((root/".screenshots").glob("*.png"))) >= 2
        assert any(m["role"]=="user" and isinstance(m["content"], list) for m in observed)
        names = [s["function"]["name"] for s in rt._tool_specs(workflow.workers["tester"])]
        assert set(names) == {"browser","report","compress"}
    finally:
        rt.log.close()


def test_instance_named_shots_choice_fields_and_layout_length_are_compatible(tmp_path):
    pytest.importorskip("playwright.sync_api")
    root = tmp_path / "site"
    root.mkdir()
    (root/"index.html").write_text(
        '<select onchange="document.querySelector(\'p\').textContent=this.value">'
        '<option value="start">pick</option><option value="g-1">group</option></select><p>none</p>')
    external = build()
    flow = WorkflowDef.from_dict({
        "name": "analyze", "entry": "owner", "limits": {"shared_workspace": True},
        "workers": {"owner": {"role": "Validate a page.", "tools": ["browser", "report"], "explicit_tools": True}},
    }, tmp_path, known_tools=set(external))
    requests = [
        {"path":"index.html", "name":"regular-initial", "settle_ms":0},
        {"actions":[{"type":"fill","selector":"select","value":"g-1"}],
         "name":"search-open","checkpoints":["group"]},
        {"actions":[{"type":"wait","ms":1}],"checkpoints":[{"n":0},{"n":1,"final":True}]},
        {"action":"layout","selectors":["select","p"], "max_chars":3000},
        {"action":"interact","name":"../escape"},
        {"action":"text","width":820,"height":720,"settle_ms":0},
        {"action":"text","reset":True,"settle_ms":0},
        {"action":"layout","selector":["select","p"],"checkpoints":{"small":"final"}},
        {"action":"layout","selector":"p","checkpoints":["wide"]},
        {"name":"window.png","checkpoints":[]},
        {"action":"layout","actions":[{"type":"fill","selector":"select","value":"g-1","wait_ms":0}],
         "selectors":["p"],"checkpoints":"selected"},
        {"action":"layout","actions":[{"type":"fill","selector":"select","value":"start","wait_ms":0}],
         "selectors":["select","p"]},
        {"action":"text","selector":"p"},
        {"action":"layout","selectors":["p"],"output":"regular.png","checkpoints":"regular"},
    ]
    steps = [tool_chunks([("browser",args)]) for args in requests]
    provider = FakeProvider([*steps, tool_chunks([("report",{"verdict":"PASS","summary":"Checked."})])])
    runtime = Runtime(flow, provider, tmp_path/"run", workspace=RunWorkspace.at(root),
                      external_tools=external, guard=Policy(root).check)
    try:
        runtime.start("Record a group selection.")
        data = [e["result"] for e in runtime.log.iter_events("tools")
                if e.get("tool")=="browser" and e["type"]=="tool_result"]
        assert all(value.startswith("{") for value in data[:4]), data
        frames = [json.loads(value.splitlines()[0]) for value in data[:4]]
        assert "regular-initial" in frames[0]["screenshot"]
        assert "g-1" in frames[1]["text"]
        assert [shot["after"] for shot in frames[2]["checkpoints"]] == [0, 1]
        assert frames[3]["selector_match_count"] == 2
        assert data[4].startswith("错误") and not (root.parent/"escape.png").exists()
        assert "g-1" in data[5] and "none" in data[6]
        for row, count in zip(data[7:9],(2,1),strict=True):
            image = json.loads(row.splitlines()[0])
            assert image["selector_match_count"] == count and len(image["checkpoints"]) == 1
        assert (root/".screenshots/window.png").is_file() and data[9].startswith("{")
        combined = json.loads(data[10].splitlines()[0])
        assert combined["selector_match_count"] == 1 and "g-1" in combined["text"]
        assert combined["checkpoints"][0]["after"] == 1
        assert "@@IMAGE:" in data[10] and "@@IMAGE:" not in data[11]
        assert json.loads(data[11])["selector_match_count"] == 2
        assert json.loads(data[12])["text"] == "start"
        assert json.loads(data[13].splitlines()[0])["selector_match_count"] == 1
        assert (root/".screenshots/regular.png").is_file() and not (root/"regular.png").exists()
    finally:
        runtime.log.close()


@pytest.mark.parametrize("request_text", [True, "1", "true", "body"])
def test_browser_text_requests_share_the_existing_text_and_interact_actions(request_text):
    from forchat.model_actions import action_call
    allowed = ("page_text", "page_interact")
    name, payload = action_call("browser", {"text": request_text}, allowed)
    assert name == "page_text" and payload.get("selector", "body") == "body"
    name, payload = action_call("browser", {"action": "interact", "actions": [], "text": request_text,
                                           "output": ".screenshots/page.png"}, allowed)
    assert name == "page_interact" and payload["max_chars"] == 8000 and "text" not in payload
    with pytest.raises(ValueError):
        action_call("browser", {"text": request_text}, ("page_interact",))


def test_combining_boolean_text_and_selectors_leaves_the_selected_elements_intact():
    from forchat.model_actions import action_call
    args = {"text": "1", "selectors": ["#result", "#from"], "output": ".screenshots/page.png"}
    name, payload = action_call("browser", args, ("page_interact", "page_text"))
    assert name == "page_interact" and payload["selectors"] == args["selectors"] and "text" not in payload
    with pytest.raises(ValueError):
        action_call("browser", {**args, "text": "#other"}, ("page_text", "page_interact"))


def test_layout_checkpoint_requires_capture_permission():
    from forchat.model_actions import action_call

    with pytest.raises(ValueError):
        action_call("browser", {"action":"layout", "checkpoints":["wide"]}, ("page_layout",))
    with pytest.raises(ValueError, match="交互权限"):
        action_call("browser", {"action":"layout", "actions":[{"type":"reload"}]}, ("page_layout",))


def test_reading_text_does_not_grant_interaction():
    from forchat.model_actions import action_call

    with pytest.raises(ValueError,match="交互权限"):
        action_call("browser", {"action":"text", "actions":[{"type":"reload"}]}, ("page_text",))
