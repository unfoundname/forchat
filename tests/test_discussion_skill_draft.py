"""Dot attaches only visible, compatible user-provided skills to a workflow draft."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from test_dot_memory_runtime import _reply_to
from test_project_task_input import _image
from test_workflow_desktop import request, serving

from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.template_inventory import workflow_worker_detail
from forchat.tool_bridge import build
from forchat.workflow_registry import WorkflowRegistry


def _skill_text(required_tool):
    return (
        "---\nname: inspect-focus\ndescription: Check keyboard focus.\n"
        f"required-tools: {required_tool}\n---\n"
        "Measure the focus indicator in the selected screenshot.\n"
    )


@pytest.mark.parametrize("source", ["earlier", "current", "other-session", "future", "image", "missing-tool"])
def test_dot_drafts_a_skill_from_the_bound_turn(tmp_path, monkeypatch, source):
    builtin, installed = tmp_path / "builtin", tmp_path / "installed"
    definition_path = builtin / "delivery" / "workflow.json"
    definition_path.parent.mkdir(parents=True)
    workers = {
        "root": {"role": "Coordinate.", "can_spawn": ["verify"], "tools": ["spawn", "report"]},
        "verify": {"role": "Verify the product.", "tools": ["read", "report"]},
    }
    definition_path.write_text(json.dumps({"name": "delivery", "workers": workers}), encoding="utf-8")
    original = definition_path.read_bytes()
    catalog = WorkflowRegistry(builtin, installed, tmp_path / "catalog.json")
    store = SessionStore(tmp_path / "profile")
    store.create("Dot", personal=True, workflow_id="delivery")
    other_session = store.create("Other session")["id"]
    monkeypatch.setattr("forchat.server.SessionStore", lambda _: store)
    monkeypatch.setattr("forchat.session_http._REGISTRY", catalog)
    monkeypatch.setenv("FORCHAT_SKILLS", str(tmp_path / "global-skills"))
    tool_results = []

    def respond(messages):
        results = [message["content"] for message in messages if message["role"] == "tool"]
        if not results:
            return tool_chunks([("edit_workflow", {"action": "inspect", "node": "verify"})])
        if len(results) == 1:
            inspected = json.loads(results[0])
            return tool_chunks([("edit_workflow", {"action": "draft", "node": "verify",
                                                   "base_digest": inspected["baseDigest"],
                                                   "skill_attachment_id": attachment_id})])
        tool_results.extend(results)
        return tool_chunks([("report", {"verdict": "PASS", "summary": "Finished inspecting the draft result."})])

    manager = RunManager(tmp_path / "runs", builtin, lambda: FakeProvider(respond),
                         extra_workflow_roots=[installed], external_tools_factory=build)
    skill = _skill_text("write_file" if source == "missing-tool" else "read")
    attachment = {"kind": "text", "name": "SKILL.md", "text": skill}
    if source == "image":
        attachment = {"kind": "image", "name": "SKILL.md", "media_type": "image/png",
                      "data": base64.b64encode(_image().content).decode("ascii")}
    with serving(manager) as origin:
        def message(session_id, text, attachments=()):
            return request(origin, f"/sessions/{session_id}/messages",
                           {"role": "user", "text": text, "attachments": list(attachments)})

        instruction = "Teach the verification worker this skill."
        if source == "future":
            anchor = message(DOT_SESSION, instruction)
        owner = other_session if source == "other-session" else DOT_SESSION
        upload = message(owner, instruction if source == "current" else "Provided file.", [attachment])
        attachment_id = upload["attachments"][0]["id"]
        if source == "current":
            anchor = upload
        elif source != "future":
            anchor = message(DOT_SESSION, instruction)
        _reply_to(origin, DOT_SESSION, anchor["id"])

    assert len(tool_results) == 2, tool_results
    assert original == definition_path.read_bytes()
    assert not (definition_path.parent / "skills").exists()
    assert not (tmp_path / "global-skills").exists()
    if source not in ("current", "earlier"):
        assert tool_results[1].startswith("错误："), tool_results
        assert not list(installed.glob("*/workflow.json"))
        return
    assert not tool_results[1].startswith("错误："), tool_results
    saved = json.loads(tool_results[1])
    assert saved["baseId"] == "delivery" and saved["validation"] == "configuration-passed"
    draft = catalog.get(saved["id"])
    assert draft["draft"] and not draft["enabled"]
    assert workflow_worker_detail(draft, "root")["raw"] == workers["root"]
    assert workflow_worker_detail(draft, "verify")["raw"] == {**workers["verify"], "skills": ["inspect-focus"]}
    assert (Path(draft["path"]) / "skills/inspect-focus/SKILL.md").read_text(encoding="utf-8") == skill
