"""Stable image history and delivery handoffs through real runtime entry points."""
import copy

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.primitives.runtime_compact import _strip_images
from forchat.primitives.runtime_images import (
    REFERENCE_LABEL,
    append_image_evidence,
    has_image,
    is_reference,
)
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.workflows.dispatch_paths import worker_tool_paths
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def test_review_uses_a_unique_verified_integrated_candidate_for_a_stale_slice_path(tmp_path):
    from hashlib import sha256

    page = tmp_path / "dist/preview/index.html"
    page.parent.mkdir(parents=True)
    page.write_bytes(b"integrated")
    pinned = {"dist/preview/index.html": sha256(b"integrated").hexdigest()}
    binding = {"review_candidate": pinned}
    stale = {"path": ".worktrees/run/slice/.preview/index.html"}
    for tool in ("page_interact", "read"):
        result = worker_tool_paths(binding, tool, stale, project=tmp_path)
        assert result["path"] == "dist/preview/index.html"
        assert worker_tool_paths({}, tool, stale, project=tmp_path) == stale
    pinned["docs/index.html"] = pinned["dist/preview/index.html"]
    assert worker_tool_paths(binding, "read", stale, project=tmp_path) == stale
    del pinned["docs/index.html"]
    page.write_bytes(b"changed")
    assert worker_tool_paths(binding, "read", stale, project=tmp_path) == stale


def test_short_screenshot_path_resolves_only_in_the_registered_run(tmp_path):
    initialize_snapshot_repository(tmp_path, empty=True)
    factory = GitWorktreeFactory(tmp_path, tmp_path / ".worktrees/run")
    tree = factory.target_root / "slice"
    factory.ensure_slice(tree, tmp_path)
    (tree / ".screenshots").mkdir()
    (tree / ".screenshots/test.png").write_bytes(b"png")
    request = {"path": "slice/.screenshots/test.png"}
    result = worker_tool_paths({}, "read_image", request, project=tmp_path, factory=factory)
    assert result["path"] == ".worktrees/run/slice/.screenshots/test.png"
    for name in ("write_file", "edit_file"):
        assert worker_tool_paths({}, name, request, project=tmp_path, factory=factory) == request
    (tmp_path / "slice/.screenshots").mkdir(parents=True)
    (tmp_path / request["path"]).write_bytes(b"original")
    assert worker_tool_paths({}, "read_image", request, project=tmp_path, factory=factory) == request


def test_nested_worker_reads_its_own_child_evidence_using_checkout_relative_paths(tmp_path):
    initialize_snapshot_repository(tmp_path, empty=True)
    factory = GitWorktreeFactory(tmp_path, tmp_path/".worktrees/run")
    owner = factory.target_root/"owner"
    factory.ensure_slice(owner, tmp_path)
    binding = {"slice_checkout":owner.relative_to(tmp_path).as_posix()}
    child = owner/".worktrees/child"
    factory.ensure_slice(child, owner)
    for tool, name in (("read_image",".screenshots/page.png"),("read",".evidence/result.txt")):
        path = child/name
        path.parent.mkdir()
        path.write_bytes(b"test")
        args = {"path":path.relative_to(owner).as_posix()}
        request = worker_tool_paths(binding,tool,args,project=tmp_path,factory=factory)
        assert request["path"] == path.relative_to(tmp_path).as_posix()
        assert worker_tool_paths(binding,"write_file",args,project=tmp_path,factory=factory) == args
        outsider = {"path":".worktrees/unregistered/"+name}
        assert worker_tool_paths(binding,tool,outsider,project=tmp_path,factory=factory) == outsider


def test_screenshot_prefix_survives_new_images_and_reference_promotion(monkeypatch):
    monkeypatch.setenv("FORCHAT_MAX_IMAGES", "2")

    def picture(value, label="capture"):
        return {"role": "user", "content": [{"type": "text", "text": label},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + value}}]}

    messages = []
    append_image_evidence(messages, [picture("a"), picture("b")])
    prefix = copy.deepcopy(messages)
    append_image_evidence(messages, [picture("c"), picture("a", REFERENCE_LABEL + "a）")] * 2)
    assert messages[:2] == prefix
    assert len(messages) == 4 and sum(map(has_image, messages)) == 3
    _strip_images(messages, keep_last=2)
    assert is_reference(messages[0]) and has_image(messages[2])


def test_required_document_delivered_and_finished_owner_retained(tmp_path):
    workspace = RunWorkspace.at(tmp_path / "project")
    (workspace.root / "map.md").write_text("Audio capture -> media/mic.ts", encoding="utf8")
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "handoff", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {"root": {"role": "coordinate", "can_spawn": ["builder"], "tools": ["spawn", "read", "report"]},
                    "builder": {"role": "build", "tools": ["read", "report"], "require_dispatch_reading": True}},
    }, tmp_path, known_tools=set(tools))
    base = {"template": "builder", "task": "Package the client", "dedupe_key": "owner:build", "wait": True}
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])
    script = TemplateResponder({"root": [
        tool_chunks([("spawn", dict(base, **extra))]) for extra in
        ({}, {"required_reads": ["missing.md"]}, {"required_reads": ["map.md"]}, {"required_reads": ["map.md"]})
    ] + [report], "builder": [report]})
    observed = []

    def respond(messages):
        if "模板 builder" in messages[0]["content"]:
            observed.append(messages[1]["content"])
        return script(messages)

    runtime = Runtime(workflow, FakeProvider(respond), tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        runtime.start("Deliver the client")
        assert len(observed) == 1 and "media/mic.ts" in observed[0]
        assert len(runtime.workers) == 2
        assert len(runtime.log.query(type="spawn_rejected")) == 2
        assert runtime.log.query(type="spawn_deduplicated")
    finally:
        runtime.log.close()


def test_image_evidence_in_bound_project_stays_inside(tmp_path, monkeypatch):
    from forchat.isolation import workspace_scope
    from forchat.primitives.runtime_images import image_message

    project = tmp_path / "project"
    project.mkdir()
    (project / "capture.png").write_bytes(b"fixture")
    other = tmp_path / "other.png"
    other.write_bytes(b"outside")
    monkeypatch.setenv("FORCHAT_VISION", "1")
    with workspace_scope(project):
        assert image_message("@@IMAGE:capture.png@@") is not None
        assert image_message(f"@@IMAGE:{other}@@") is None
