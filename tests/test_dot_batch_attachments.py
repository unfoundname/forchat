"""A Dot batch hands each project's worker only its selected conversation originals."""
import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from forchat.dot_dispatch import DotDispatch, DotInputError
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_attachments import AttachmentInput
from forchat.session_http import _workflow_available
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.workflow_registry import WorkflowRegistry


def test_batch_freezes_each_projects_selected_originals(tmp_path):
    catalog = tmp_path / "workflows"
    package = catalog / "build"
    package.mkdir(parents=True)
    (package / "workflow.json").write_text(json.dumps({
        "name": "build", "entry": "root", "workers": {"root": {"role": "Deliver", "tools": ["report"]}},
    }), encoding="utf-8")
    registry = WorkflowRegistry(catalog, tmp_path / "installed", tmp_path / "registry.json")
    store = SessionStore(tmp_path / "sessions")
    dot = store.create("Dot", DOT_SESSION, "Dot", personal=True)["id"]
    image = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(image, format="PNG")
    originals = [AttachmentInput("image", "reference.png", image.getvalue(), "image/png"),
                 AttachmentInput("text", "outline.txt", b"Original outline")]
    earlier = store.add_message(dot, "user", "两个项目的参考", originals)
    approved = store.add_message(dot, "user", "分别使用原图和大纲，现在开工")
    ids = [item["id"] for item in earlier["attachments"]]
    projects = [{"name": "Map", "goal": "Use the image", "attachment_ids": [ids[0]]},
                {"name": "Editor", "goal": "Use the outline", "attachment_ids": [ids[1]]}]
    model = FakeProvider(lambda _: tool_chunks([("report", {"verdict": "PASS", "summary": "OK"})]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        manager = RunManager(tmp_path / "runs", catalog, lambda: model, thread_pool=pool)
        dispatch = DotDispatch(manager, store, registry, approved["id"], _workflow_available)
        with pytest.raises(ValueError, match="同一会话"):
            dispatch.submit("build", [projects[0], {**projects[1], "attachment_ids": ["a-" + "0" * 32]}])
        assert not list(manager.runs_root.glob("batch-*"))
        assert not {"Map", "Editor"}.intersection(row["name"] for row in store.list_projects())
        batch = dispatch.submit("build", projects)
        replay = dispatch.submit("build", projects)
        assert [row["run_id"] for row in batch["projects"]] == [row["run_id"] for row in replay["projects"]]
        record = dispatch.batch.status(batch["batch_id"])
        old = store.add_message(dot, "user", "再做两个项目")
        store.add_message(dot, "user", "撤回刚才的派工")
        stale = DotDispatch(manager, store, registry, old["id"], _workflow_available)
        with pytest.raises(DotInputError, match="新消息"):
            stale.submit("build", [{"name": "One", "goal": "One"}, {"name": "Two", "goal": "Two"}])
        assert not {"One", "Two"}.intersection(row["name"] for row in store.list_projects())
        assert len(list(manager.runs_root.glob("batch-*"))) == 2
    for project, row, original in zip(projects, record["projects"], originals, strict=True):
        workspace = manager.runs_root / row["run_id"] / "workspace"
        brief_path, = workspace.rglob("brief.json")
        brief = json.loads(brief_path.read_bytes())
        assert brief["goal"] == project["goal"] and brief["message_id"] == approved["id"]
        item, = brief["attachments"]
        assert [item["id"]] == project["attachment_ids"] and item["message_id"] == earlier["id"]
        assert (workspace / item["path"]).read_bytes() == original.content
        assert item["sha256"] == hashlib.sha256(original.content).hexdigest()
        assert item["sha256"] in row["goal"] and brief_path.relative_to(workspace).as_posix() in row["goal"]
        other = next(key for key in ids if key != item["id"])
        assert not list(workspace.rglob(f"{other}.*")) and other not in row["goal"]
