"""Edit a session's bound workflow draft through the ordinary conversation tool loop."""
from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from forchat.providers import FakeProvider, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.template_inventory import workflow_worker_detail
from forchat.tool_bridge import build
from forchat.tools.edit_workflow import bind_workflow_editor
from forchat.workflow_registry import WorkflowRegistry


def test_discussion_workflow_tool_edits_only_the_bound_definition(tmp_path, monkeypatch):
    builtin, installed = tmp_path / "builtin", tmp_path / "installed"
    bound_path = builtin / "chosen" / "workflow.json"
    other_path = builtin / "other" / "workflow.json"
    for path in (bound_path, other_path):
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "name": path.parent.name, "version": 2, "entry": "root",
            "workers": {
                "root": {"role": f"Original prompt for {path.parent.name}.",
                         "can_spawn": ["verify"], "tools": ["report"]},
                "verify": {"role": "Verify candidates.", "tools": ["report"]},
            },
        }), encoding="utf-8")
    original_bytes = {path: path.read_bytes() for path in (bound_path, other_path)}
    registry = WorkflowRegistry(builtin, installed, tmp_path / "workflow-state.json")
    monkeypatch.setattr("forchat.session_http._REGISTRY", registry)
    monkeypatch.setattr("forchat.server.SessionStore", lambda _: SessionStore(tmp_path / "sessions"))
    bound = workflow_worker_detail(registry.get("chosen"), "root")
    other = workflow_worker_detail(registry.get("other"), "root")
    revised_role = "Require a matching acceptance receipt before integration."
    tool_specs = []
    model_results = {}
    accepted_edit = {
        "action": "draft", "node": "root", "base_digest": bound["baseDigest"],
        "role_text": revised_role,
    }
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "Finished the workflow request."})])

    def respond(messages):
        prompt = next(message["content"] for message in reversed(messages) if message["role"] == "user")
        results = [message["content"] for message in messages if message["role"] == "tool"]
        model_results[prompt] = results
        count = len(results)
        if prompt == "Unbound edit":
            return tool_chunks([("edit_workflow", accepted_edit)]) if count == 0 else report
        actions = [
            {"action": "inspect"},
            {"action": "inspect", "node": "root"},
            {**accepted_edit, "workflow_id": "other"},
            {**accepted_edit, "base_digest": other["baseDigest"]},
            accepted_edit,
        ]
        return tool_chunks([("edit_workflow", actions[count])]) if count < len(actions) else report

    class RecordingProvider(FakeProvider):
        def stream(self, model, messages, tools=None):
            tool_specs.append({tool["function"]["name"]: tool["function"] for tool in tools or []})
            return super().stream(model, messages, tools)

    manager = RunManager(
        tmp_path / "runs", builtin, lambda: RecordingProvider(respond),
        extra_workflow_roots=[installed], external_tools_factory=build,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        return urllib.request.urlopen(urllib.request.Request(origin + path, data=data), timeout=10)

    def turn(workflow_id, prompt):
        with request("/sessions", {"workflow_id": workflow_id, "access_mode": "workspace"}) as response:
            session = json.load(response)
        path = f"/sessions/{session['id']}"
        with request(path + "/messages", {"role": "user", "text": prompt}) as response:
            message = json.load(response)
        with request(path + "/reply-stream", {"message_id": message["id"]}) as response:
            assert response.headers.get_content_type() == "text/event-stream"
            frames = [
                json.loads(line.removeprefix("data: "))
                for line in response.read().decode("utf-8").splitlines() if line.startswith("data: ")
            ]
        assert frames[-1].get("done") is True, frames
        with request(path) as response:
            saved = json.load(response)
        assert saved["workflow_id"] == workflow_id
        assert saved["run_ids"] == []
        events = [
            event
            for frame in frames if (event := frame.get("event", {})).get("type") == "tool_result"
            and event.get("tool") == "edit_workflow"
        ]
        assert len(events) == len(model_results[prompt])
        return model_results[prompt]

    try:
        result = turn("chosen", "Inspect and edit this workflow")
        assert len(result) == 5, result
        overview, node = map(json.loads, result[:2])
        assert overview["id"] == "chosen"
        assert overview["edges"] == [{"from": "root", "to": "verify"}]
        assert node["workflowId"] == "chosen"
        assert node["baseDigest"] == bound["baseDigest"]
        assert node["effective"]["role"] == bound["effective"]["role"]
        assert result[2].startswith("错误：")
        assert result[3].startswith("错误：")
        saved = json.loads(result[4])
        assert saved["baseId"] == "chosen"
        assert saved["version"] == 3
        assert saved["validation"] == "configuration-passed"
        assert revised_role in saved["diff"]
        assert "bash" not in tool_specs[0]
        assert "required_check_receipt" in tool_specs[0]["edit_workflow"]["description"]
        draft = registry.get(saved["id"])
        assert draft["draft"] is True and draft["enabled"] is False
        draft_node = workflow_worker_detail(draft, "root")
        assert draft_node["effective"]["role"] == revised_role
        assert draft_node["raw"]["can_spawn"] == bound["raw"]["can_spawn"]
        assert draft_node["raw"]["tools"] == bound["raw"]["tools"]
        change = json.loads((installed / saved["id"] / "workflow-change.json").read_bytes())
        assert change["validation"] == "pending"

        unbound = turn(None, "Unbound edit")
        assert len(unbound) == 1 and unbound[0].startswith("错误："), unbound
        assert [item.name for item in installed.iterdir()] == [saved["id"]]
        assert all(path.read_bytes() == original for path, original in original_bytes.items())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_editor_discovers_and_mounts_a_named_skill_without_copying_the_node(tmp_path, monkeypatch):
    library = tmp_path / "skills"
    manifest = library / "receipt-review" / "SKILL.md"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("---\nname: receipt-review\ndescription: Verify the release receipt\n"
                        "required-tools: [read]\n---\nLOOKUP-RECEIPT-MARKER\n", encoding="utf-8")
    monkeypatch.setenv("FORCHAT_SKILLS", str(library))
    package = tmp_path / "builtin" / "selected"
    package.mkdir(parents=True)
    raw_node = {"role": "Review the release candidate.", "tools": ["read", "report"]}
    (package / "workflow.json").write_text(json.dumps({"name": "selected", "entry": "verify",
                                                      "workers": {"verify": raw_node}}), encoding="utf-8")
    catalog = WorkflowRegistry(package.parent, tmp_path / "installed", tmp_path / "state.json")
    invoke = bind_workflow_editor(catalog, "selected")["edit_workflow"][1]
    inventory = json.loads(invoke(json.dumps({"action": "skills"})))["availableSkills"]
    assert inventory == [{"name": "receipt-review", "description": "Verify the release receipt",
                          "requiredTools": ["read"]}]
    inspected = json.loads(invoke(json.dumps({"action": "inspect", "node": "verify"})))
    draft = {"action": "draft", "node": "verify", "base_digest": inspected["baseDigest"],
             "skill_name": "receipt-review"}
    assert invoke(json.dumps({**draft, "raw": {**raw_node, "tools": ["bash"]}})).startswith("错误：")
    saved = json.loads(invoke(json.dumps(draft)))
    revised = workflow_worker_detail(catalog.get(saved["id"]), "verify")
    assert revised["effective"]["skills"] == ["receipt-review"]
    assert revised["effective"]["tools"] == raw_node["tools"]
    assert inspected["raw"] == workflow_worker_detail(catalog.get("selected"), "verify")["raw"] == raw_node


def test_personal_dot_can_create_edit_and_enable_a_specific_revision(tmp_path):
    catalog = WorkflowRegistry(tmp_path / "builtin", tmp_path / "installed", tmp_path / "state.json")
    editor = bind_workflow_editor(catalog, None, library=tmp_path / "cases")["edit_workflow"][1]

    def call(action, **args):
        return json.loads(editor(json.dumps({"action": action, **args})))

    draft = call("create", workflow_id="weekly", name="每周小结", requirement="汇总当前项目的变更")
    assert draft["enabled"] is False
    node = call("inspect", workflow_id="weekly", node="root")
    assert "汇总当前项目的变更" in node["effective"]["role"]
    revision = call("draft", workflow_id="weekly", node="root", base_digest=node["baseDigest"],
                    role_text="按模块归纳变更并提交 report。")
    saved = call("enable", workflow_id=revision["id"])
    assert saved["enabled"] and saved["validation"] == "configuration-passed"
    assert catalog.get("weekly")["enabled"] is False
    assert call("inspect", workflow_id=revision["id"], node="root")["effective"]["role"] == "按模块归纳变更并提交 report。"
    ordinary = bind_workflow_editor(catalog, "weekly")["edit_workflow"][1]
    assert ordinary(json.dumps({"action": "enable", "workflow_id": "weekly"})).startswith("错误：")
