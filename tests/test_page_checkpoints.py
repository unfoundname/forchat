"""Named visual states share a real browser session, never another owner's proof."""
import json
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat.isolation import visual_worktree_scope, workspace_scope
from forchat.policy import Policy
from forchat.primitives import EventLog, RunWorkspace
from forchat.primitives.runtime_images import image_markers, image_message
from forchat.primitives.tool_context import tool_context
from forchat.primitives.types import WorkerInstance
from forchat.tools.page_interact import page_interact
from forchat.workflows.dispatch_paths import worker_tool_paths
from forchat.workflows.visual_evidence import captured_states, required_image_problem


def _binding():
    return {"slice_checkout":".worktrees/local","acceptance_cases":[
        {"name":key, "setup":"open", "expected":key, "required_image":".screenshots/"+key+".png"}
        for key in ("initial","shown","restored")
    ]}


def test_long_worker_image_survives_capture_read_vision_and_fresh_proof(tmp_path, monkeypatch):
    from forchat.atomic_file import native_path
    from forchat.tools.read_image import read_image
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setenv("FORCHAT_VISION","1")
    folder = ".worktrees/slice"
    tree = tmp_path / folder
    tree.mkdir(parents=True)
    (tree/"index.html").write_text("<main>long path</main>")
    relative = ".screenshots/" + "evidence-0123456789/"*12 + "long-worker-page.png"
    target = tree / relative
    assert len(str(target))>280
    binding = {"slice_checkout":folder,"acceptance_cases":[{"name":"state","required_image":relative}]}
    rt = SimpleNamespace(workspace=RunWorkspace.at(tmp_path),log=EventLog(tmp_path/"log"),_live_messages={},
                         wf=SimpleNamespace(entry="root",workers={"root":SimpleNamespace(require_acceptance_plan=True)}))
    worker = WorkerInstance("owner","work","Verify",dispatch_preflight=binding)
    try:
        with workspace_scope(tmp_path),visual_worktree_scope(folder):
            shot = page_interact(**worker_tool_paths(binding,"page_interact",{
                "path":"index.html","actions":[],"settle_ms":0,"checkpoints":{"state":0}}))
            assert shot.startswith("{"), shot
            assert Path(native_path(target)).is_file()
            read_back = read_image((Path(folder)/relative).as_posix())
            assert read_back == f"@@IMAGE:{target}@@"
            assert image_message(read_back) and image_message(image_markers("page_interact",shot)[0])
            rt._live_messages[worker.id]=[image_message(read_back)]
            rt.log.append("tool_call",worker_id=worker.id,delivery=1,tool="run_checks")
            rt.log.append("checks_result",worker_id=worker.id,delivery=1,passed=True,receipt={"baseline":"bound"})
            rt.log.append("tool_result",worker_id=worker.id,delivery=1,tool="page_interact",
                          **captured_states(rt,worker,shot))
            assert not required_image_problem(rt,worker)
            assert read_image(str(target.with_name("missing.png"))).startswith("错误")
            assert image_message(f"@@IMAGE:{tmp_path.parent/'outside.png'}@@") is None
    finally:
        rt.log.close()


def test_checkpoints_count_only_the_actions_in_this_call(tmp_path):
    with workspace_scope(tmp_path):
        result = page_interact(path="index.html", checkpoints={".screenshots/result.png":6},
                               actions=[{"type":"wait","ms":1},{"type":"wait","ms":1}])
    assert "本次" in result and "0 到 2" in result and "不累计" in result
    assert not (tmp_path/".screenshots/result.png").exists()


def test_final_label_and_same_frame_targets_need_no_step_number(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Page
    bound = {**_binding(),"screenshot_owner":"reviewer"}
    tree = tmp_path/bound["slice_checkout"]
    tree.mkdir(parents=True)
    (tree/"index.html").write_text('<button onclick="this.textContent=123">before</button>')
    calls = []
    original = Page.screenshot
    def count(self, **kwargs):
        calls.append(True)
        return original(self, **kwargs)
    monkeypatch.setattr(Page,"screenshot",count)
    request = {"path":"index.html","settle_ms":0,"actions":[{"type":"click","selector":"button","wait_ms":0}],
               "checkpoints":["shown","restored"]}
    args = worker_tool_paths(bound,"page_interact",request)
    assert not Policy(tmp_path).check("page_interact",json.dumps(args),[bound["slice_checkout"]])
    with workspace_scope(tmp_path),visual_worktree_scope(bound["slice_checkout"]):
        result = page_interact(**args)
    assert result.startswith("{"), result
    info = json.loads(result.splitlines()[0])
    assert len(calls)==1
    assert "123" in info["text"]
    assert [c["after"] for c in info["checkpoints"]] == [1,1]
    assert info["screenshot"] == info["checkpoints"][0]["screenshot"]
    assert info["sha256"] == info["checkpoints"][0]["sha256"] == info["checkpoints"][1]["sha256"]
    assert {p.relative_to(tree).as_posix() for p in tree.rglob("*.png")} == {
        ".screenshots/reviewer/shown.png", ".screenshots/reviewer/restored.png"}
    assert not (tmp_path/".screenshots").exists()
    assert request["checkpoints"] == ["shown","restored"]


def test_intermediate_capture_keeps_automatic_final_without_explicit_output(tmp_path):
    pytest.importorskip("playwright.sync_api")
    (tmp_path/"index.html").write_text('<button onclick="this.textContent=123">before</button>')
    with workspace_scope(tmp_path):
        result = page_interact(path="index.html",actions=[{"type":"click","selector":"button","wait_ms":0}],
                               checkpoints={"before":0}, settle_ms=0)
    info = json.loads(result.splitlines()[0])
    early, = info["checkpoints"]
    assert "before" in early["text"] and "123" in info["text"]
    assert Path(info["screenshot"]).parent == tmp_path/".screenshots"
    assert info["sha256"] != early["sha256"]
    assert len(image_markers("page_interact",result)) == 2


@pytest.mark.parametrize("bad",["",["initial","initial"],["shown",{}],
                                ["shown","../outside.png"],"../outside.png",{"shown":"6"}])
def test_final_labels_cannot_replace_other_required_evidence(bad):
    with pytest.raises(ValueError):
        worker_tool_paths(_binding(),"page_interact",{"checkpoints":bad})


def test_unassigned_frame_can_be_inspected_without_certifying_an_acceptance_case(tmp_path):
    from types import SimpleNamespace

    pytest.importorskip("playwright.sync_api")
    bound = _binding()
    bound["acceptance_cases"] = bound["acceptance_cases"][1:]
    bound["screenshot_owner"] = "reviewer"
    tree = tmp_path / bound["slice_checkout"]
    tree.mkdir(parents=True)
    (tree / "index.html").write_text("<main>ready</main>", encoding="utf8")
    args = worker_tool_paths(bound, "page_interact", {
        "path":"index.html", "settle_ms":0, "checkpoints":["initial"]})
    with workspace_scope(tmp_path), visual_worktree_scope(bound["slice_checkout"]):
        result = page_interact(**args)
    info = json.loads(result.splitlines()[0])
    actual = Path(info["screenshot"])
    assert actual.is_file() and actual.parent == tree / ".screenshots/reviewer"
    rt = SimpleNamespace(workspace=SimpleNamespace(root=tmp_path))
    assert not captured_states(rt, SimpleNamespace(dispatch_preflight=bound), result)
    for output in [".screenshots/shown.png", ".screenshots/reviewer/shown.png"]:
        with pytest.raises(ValueError):
            worker_tool_paths(bound, "page_interact", {"output":output, "checkpoints":"initial"})


def test_final_frame_shorthand_obeys_scope_and_frozen_labels(tmp_path):
    bound = _binding()
    for invalid in (".worktrees/peer/.screenshots/other.png", ["../other.png"]):
        assert Policy(tmp_path).check("page_interact",json.dumps({"checkpoints":invalid}),[bound["slice_checkout"]])
    with pytest.raises(ValueError):
        worker_tool_paths(bound,"page_interact",{"checkpoints":"missing","output":".screenshots/shown.png"})
    assert worker_tool_paths(bound,"page_interact",{"actions":[]}) == {"actions":[]}


def test_named_checkpoint_and_final_output_work_together(tmp_path):
    pytest.importorskip("playwright.sync_api")
    bound = _binding()
    tree = tmp_path / bound["slice_checkout"]
    tree.mkdir(parents=True)
    (tree / "index.html").write_text(
        '<button onclick="this.textContent=123">before</button>', encoding="utf8")
    args = worker_tool_paths(bound, "page_interact", {
        "path": "index.html", "checkpoints": {"initial": 0, "shown": 1},
        "actions": [{"type": "click", "selector": "button"}],
        "output": ".screenshots/final.png", "settle_ms": 0,
    })
    with workspace_scope(tmp_path), visual_worktree_scope(bound["slice_checkout"]):
        result = page_interact(**args)
        assert not result.startswith("错误"), result
        frames = json.loads(result.splitlines()[0])["checkpoints"]
        assert "before" in frames[0]["text"] and "123" in frames[1]["text"]
        archive = tree / ".screenshots"
        assert (archive / "shown.png").read_bytes() == (archive / "final.png").read_bytes()
        assert (archive / "initial.png").read_bytes() != (archive / "final.png").read_bytes()
        assert not (tmp_path / ".screenshots").exists()


def test_early_named_checkpoint_survives_when_the_final_path_was_repeated(tmp_path):
    pytest.importorskip("playwright.sync_api")
    bound = _binding()
    tree = tmp_path / bound["slice_checkout"]
    tree.mkdir(parents=True)
    (tree/"index.html").write_text('<button onclick="this.innerText=123">before</button>')
    args = worker_tool_paths(bound, "page_interact", {
        "path": "index.html", "checkpoints":{"initial":0},
        "actions":[{"type":"click","selector":"button","wait_ms":0}],
        "output":".screenshots/initial.png", "settle_ms":0})
    with workspace_scope(tmp_path), visual_worktree_scope(bound["slice_checkout"]):
        result = page_interact(**args)
    assert not result.startswith("错误"), result
    info = json.loads(result.splitlines()[0])
    first, = info["checkpoints"]
    assert Path(first["screenshot"]) == tree/".screenshots/initial.png"
    assert "before" in first["text"] and "123" in info["text"]
    assert Path(info["screenshot"]).parent == tree/".screenshots"
    assert Path(info["screenshot"]).read_bytes() != Path(first["screenshot"]).read_bytes()
    assert len(image_markers("page_interact", result)) == 2


def test_freeform_checkpoint_labels_are_local_and_do_not_shadow_planned_proof(tmp_path):
    pytest.importorskip("playwright.sync_api")
    binding = {"slice_checkout": ".worktrees/local", "screenshot_owner": "reviewer"}
    tree = tmp_path / binding["slice_checkout"]
    tree.mkdir(parents=True)
    (tree / "index.html").write_text("<main>ready</main>", encoding="utf8")
    label = "预览页 & 和 < 名字在浏览器显示正确"
    args = worker_tool_paths(binding, "page_interact", {
        "path": "index.html", "checkpoints": {label: 0}, "output": ".screenshots/final.png",
    })
    assert not Policy(tmp_path).check("page_interact", json.dumps(args), [binding["slice_checkout"]])
    with workspace_scope(tmp_path), visual_worktree_scope(binding["slice_checkout"]):
        result = page_interact(**args)
        assert not result.startswith("错误"), result
        assert (tree / ".screenshots/reviewer/final.png").is_file()
        assert len(list((tree / ".screenshots/reviewer").glob("*.png"))) == 1
        assert len(image_markers("page_interact", result)) == 1
    shots = worker_tool_paths(binding, "page_interact", {"checkpoints": {"卡片1-张三": 0, "R&D": 1}})
    assert all(p.startswith(".worktrees/local/.screenshots/reviewer/") and p.endswith(".png")
               for p in shots["checkpoints"])


def test_supplementary_named_frames_cannot_take_the_place_of_required_evidence():
    bound = _binding()
    request = {"output":".screenshots/recovered.png","actions":[{"type":"click","selector":"button"}],
               "checkpoints":{"error-state":0, "retry-ok":1}}
    paths = worker_tool_paths(bound,"page_interact",request)["checkpoints"]
    assert len(paths)==2 and paths[".worktrees/local/.screenshots/recovered.png"]==1
    assert not any(p.endswith("/initial.png") for p in paths)
    for invalid in ("../initial.png",".screenshots/unknown.png","file.png"):
        with pytest.raises(ValueError):
            worker_tool_paths(bound,"page_interact",{**request,"checkpoints":{invalid:0}})


def test_two_criteria_at_one_step_share_one_frame_and_still_record_both_names(tmp_path):
    pytest.importorskip("playwright.sync_api")
    (tmp_path/"index.html").write_text('<button onclick="this.textContent=42">ready</button>')
    with workspace_scope(tmp_path):
        result = page_interact(path="index.html", settle_ms=0,
                               actions=[{"type":"click","selector":"button","wait_ms":0}],
                               checkpoints={".screenshots/a.png":1,".screenshots/b.png":1},
                               output=".screenshots/b.png")
    assert not result.startswith("错误"), result
    state = json.loads(result.splitlines()[0])
    a,b = state["checkpoints"]
    assert a["sha256"] == b["sha256"] == state["sha256"] and "42" in a["text"]
    assert a["after"] == b["after"] == 1 and b["same_frame_as"] == a["screenshot"]
    assert (tmp_path/".screenshots/a.png").read_bytes() == (tmp_path/".screenshots/b.png").read_bytes()
    assert len(list((tmp_path/".screenshots").glob("*.png"))) == 2


def test_motion_uses_its_own_trigger_between_last_action_and_final_output(tmp_path):
    pytest.importorskip("playwright.sync_api")
    pytest.importorskip("PIL.Image")
    (tmp_path / "index.html").write_text(
        '<button id="next" onclick="this.textContent=123">before</button>', encoding="utf8")
    motion = {"id": "click", "selector": "#next", "trigger": {"type": "click", "selector": "#next"},
              "sample_ms": [0], "settled_ms": 500,
              "assertions": [{"at": "after", "property": "width", "min": 1}]}
    with workspace_scope(tmp_path):
        result = page_interact(path="index.html", actions=[], settle_ms=0, motion=motion,
                               checkpoints={"触发前":0,".screenshots/end.png":"final"},output=".screenshots/end.png")
    assert not result.startswith("错误"), result
    data = json.loads(result.splitlines()[0])
    assert "before" in data["checkpoints"][0]["text"] and "123" in data["text"]
    assert data["checkpoints"][0]["sha256"] != data["sha256"]
    assert data["checkpoints"][1]["sha256"] == data["sha256"]
    assert "123" in data["checkpoints"][1]["text"]
    assert data["motion"]["montage"] in result.splitlines()[-1]
    assert len(image_markers("page_interact", result)) == 3


def test_invalid_destinations_and_steps_fail_before_browser_launch(tmp_path, monkeypatch):
    from importlib import import_module
    module = import_module("forchat.tools.page_interact")
    monkeypatch.setattr(module,"_interactive_page",lambda *a,**k:pytest.fail("must validate before starting"))
    bound = _binding()
    root = tmp_path/bound["slice_checkout"]
    root.mkdir(parents=True)
    with workspace_scope(tmp_path), visual_worktree_scope(bound["slice_checkout"]):
        for states in ({"../absent":0},{"initial":0, ".screenshots/initial.png":1},None,[]):
            with pytest.raises(ValueError):
                worker_tool_paths(bound,"page_interact",{"checkpoints":states})
        for states in ({}, {".screenshots/a.png":1},{".screenshots/a.png":True},
                       {"file.png":0},
                       {"../other/.screenshots/a.png":0},{".screenshots/file.jsx":0},
                       {".screenshots/../../other.png":0}):
            args = {"path":"index.html", "checkpoints":states}
            if states:
                args = worker_tool_paths({"slice_checkout":bound["slice_checkout"]},"page_interact",args)
            assert page_interact(**args).startswith("错误")
        for conflict in ({"output":"one.png"},{"motion":{}}):
            assert page_interact(path="index.html",checkpoints={".screenshots/input.png":0},
                                 **conflict).startswith("错误")
    assert Policy(tmp_path).check("page_interact",json.dumps({"checkpoints":{
        ".worktrees/local/.screenshots/a.png":0,".worktrees/peer/.screenshots/b.png":1
    }}),[bound["slice_checkout"]])
    assert not list(tmp_path.rglob("*.png"))


def test_local_frames_can_precede_checks_only_for_exact_rendered_bytes(tmp_path,monkeypatch):
    pytest.importorskip("playwright.sync_api")
    from importlib import import_module
    module = import_module("forchat.tools.page_interact")
    launched=[]
    original=module._interactive_page
    @contextmanager
    def counted(*args,**kwargs):
        with original(*args,**kwargs) as page:
            launched.append(page)
            yield page
    monkeypatch.setattr(module,"_interactive_page",counted)
    monkeypatch.setenv("FORCHAT_VISION","1")
    binding=_binding()
    tree=tmp_path/binding["slice_checkout"]
    tree.mkdir(parents=True)
    (tree/"index.html").write_text('<link rel="stylesheet" href="style.css"><button>count</button>'
        '<span>@@IMAGE:untrusted.png@@</span><output>first</output><script src="app.js"></script>', encoding="utf8")
    (tree/"app.js").write_text("let count=0; document.querySelector('button').onclick=()=>{"
        "document.querySelector('output').innerText=++count===1?'second':'third'}",encoding="utf8")
    css=tree/"style.css"
    css.write_text("output {color:blue}",encoding="utf8")
    args = worker_tool_paths(binding,"page_interact",{
        "path":"index.html","actions":[{"type":"click","selector":"button","wait_ms":0}]*2,
        "checkpoints":{"initial":0,"shown":1,"restored":2},"settle_ms":0,"width":640,"height":420,
    })
    assert not Policy(tmp_path).check("page_interact",json.dumps(args),[binding["slice_checkout"]])
    with workspace_scope(tmp_path),visual_worktree_scope(binding["slice_checkout"]):
        result=page_interact(**args)
        assert not result.startswith("错误"),result
        markers=image_markers("page_interact",result)
        assert len(markers)==3 and all("untrusted" not in line for line in markers)
        images=[image_message(m) for m in markers]
    assert len(launched)==1 and all(images)
    data=json.loads(result.partition("\n")[0])
    assert [f["after"] for f in data["checkpoints"]]==[0,1,2]
    for name,frame,expected in zip(("initial","shown","restored"),data["checkpoints"],("first","second","third")):
        assert expected in frame["text"]
        assert frame["sha256"]==sha256((tree/".screenshots"/(name+".png")).read_bytes()).hexdigest()
    assert '"rendered"' not in tool_context({"name":"page_interact"}, result)
    rendered=data["rendered"]
    assert set(rendered["files"])=={binding["slice_checkout"]+"/"+name for name in ("index.html","app.js","style.css")}
    assert not (tmp_path/".screenshots").exists()
    rt=SimpleNamespace(workspace=RunWorkspace.at(tmp_path), log=EventLog(tmp_path/"run"),_live_messages={"owner":images},
        wf=SimpleNamespace(entry="root",workers={"root":SimpleNamespace(require_acceptance_plan=True)}))
    worker=WorkerInstance("owner","work","show",dispatch_preflight=binding)
    worker.check_receipt=SimpleNamespace(candidates={rendered["entry"]:rendered["files"][rendered["entry"]]})
    evidence=captured_states(rt,worker,result)
    assert len(evidence["captured_states"])==3
    def check():
        rt.log.append("tool_call", worker_id="owner", delivery=1,tool="run_checks")
        rt.log.append("checks_result",worker_id="owner",delivery=1,passed=True,receipt={"baseline":"locked"})

    def capture(owner,proof):
        rt.log.append("tool_result",worker_id=owner,delivery=1,tool="page_interact",**proof)

    capture("reviewer",evidence)
    check()
    assert required_image_problem(rt,worker)  # Same image, wrong worker.
    rt.log.append("checks_invalidated",worker_id="owner",delivery=1)
    capture("owner",{"captured_states":evidence["captured_states"]})
    check()
    assert required_image_problem(rt,worker)  # A pre-check URL has no pinned bytes.
    rt.log.append("checks_invalidated",worker_id="owner",delivery=1)
    capture("owner",evidence)
    check()
    assert not required_image_problem(rt,worker)
    check()
    assert not required_image_problem(rt,worker)
    worker.check_receipt=SimpleNamespace(candidates={"another.html":"not-the-entry"})
    assert required_image_problem(rt,worker)
    worker.check_receipt=SimpleNamespace(candidates=rendered["files"])
    css.write_text("output {color:red}",encoding="utf8")
    assert required_image_problem(rt,worker)
    css.write_text("output {color:blue}",encoding="utf8")
    assert not required_image_problem(rt,worker)
    # Rebinding local self-check inputs should rehash an already rendered page.
    # The prior view is still only a pre-check image for the new scope.
    previous_workflow = rt.wf
    from test_requirement_plan import _workflow
    rt.wf = _workflow()
    rt.log.append("tool_call",worker_id="owner",delivery=1,tool="run_checks")
    rt.log.append("checks_result",worker_id="owner",delivery=1,passed=True,receipt={"baseline":"more inputs"})
    assert not required_image_problem(rt,worker)
    css.write_text("output {color:red}",encoding="utf8")
    assert required_image_problem(rt,worker)
    css.write_text("output {color:blue}",encoding="utf8")
    rt.wf = previous_workflow
    capture("owner",evidence)
    # Even identical files in another branch are no proof of the signed checkout.
    rt.wf.workers["root"].coordination_only = True
    foreign = ".worktrees/other/index.html"
    (tmp_path / foreign).parent.mkdir(parents=True)
    (tmp_path / foreign).write_bytes((tree / "index.html").read_bytes())
    other_render = {**rendered, "entry": foreign, "files": {foreign: rendered["files"][rendered["entry"]]}}
    capture("owner", {**evidence, "rendered": other_render})
    assert "其他工作树" in required_image_problem(rt, worker)
    capture("owner", evidence)
    assert not required_image_problem(rt, worker)
    bad={"initial": {}}  # Only the host's exact screenshot path can change a receipt.
    capture("owner",{"captured_states":bad})
    assert not required_image_problem(rt,worker)
    path=".screenshots/shown.png"
    failed={**evidence["captured_states"][path],"pageErrors":1}
    capture("owner",{"captured_states":{path:failed}})
    assert "页面异常" in required_image_problem(rt,worker)
    capture("owner",evidence)
    (tree/path).write_bytes((tree/".screenshots/initial.png").read_bytes())
    assert required_image_problem(rt,worker)
    rt.log.close()


def test_unambiguous_reverse_checkpoint_map_keeps_original_output_bindings():
    from forchat.workflows.dispatch_paths import checkpoint_map
    raw = {"0":"shown", "final":"restored"}
    assert checkpoint_map(raw) == {"shown":0,"restored":"final"}
    assert worker_tool_paths(_binding(), "page_interact", {"checkpoints":{"final": "shown"}}) == (
        worker_tool_paths(_binding(), "page_interact", {"checkpoints": "shown"}))
    assert raw == {"0":"shown", "final":"restored"}
    with pytest.raises(ValueError):
        checkpoint_map({"0":"shown", "final":"shown"})
    extra = worker_tool_paths(_binding(), "page_interact", {"checkpoints": {"final":"not-assigned"}})
    assert extra == worker_tool_paths(_binding(), "page_interact", {"checkpoints": "not-assigned"})
    assert next(iter(extra["checkpoints"])).startswith(".worktrees/local/.screenshots/frame-")
