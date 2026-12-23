"""Personal Dot selects a project, adapts a workflow and opens the actual run."""
import json
import threading
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

from test_project_tasks import _wait

from forchat.providers import FakeProvider, tool_chunks
from forchat.server import _make_handler
from forchat.server_manager import RunManager
from forchat.tool_bridge import build
from forchat.workflow_registry import WorkflowRegistry


@contextmanager
def _desktop_api(manager):
    handler = _make_handler(manager)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(path, payload=None):
            body = None if payload is None else json.dumps(payload).encode("utf-8")
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}" + path, data=body, timeout=20) as reply:
                return reply.read()

        try:
            yield request
        finally:
            server.shutdown()
            thread.join(timeout=5)
            handler.stop_triggers()


def test_dot_creates_single_project_edits_workflow_and_reads_its_run(tmp_path, monkeypatch):
    builtin, installed = tmp_path / "builtin", tmp_path / "installed"
    source = builtin / "sample" / "workflow.json"
    source.parent.mkdir(parents=True)
    original = {"name": "sample", "version": 1, "entry": "writer", "workers": {
        "writer": {"role": "Produce a delivery.", "tools": ["write_artifact", "report"]}}}
    source.write_text(json.dumps(original), encoding="utf-8")
    catalog = WorkflowRegistry(builtin, installed, tmp_path / "registry.json")
    monkeypatch.setattr("forchat.session_http._REGISTRY", catalog)
    directory = tmp_path / "controller"
    project_prompt = f"新建单个项目手柄，工作目录使用 {directory}，并选中它。"
    workflow_prompt = "把 sample 的交付者改成须附操作说明，启用新版本。"
    start_prompt = "用刚启用的工作流给手柄项目生成一份操作说明，现在开工。"
    history_prompt = "打开这个项目刚才那次运行的报告和产物。"
    revised_role = "Produce the controller operating instructions and attach the guide."
    project_id = workflow_id = run_id = None
    receipts = {}

    def call(tool, **arguments):
        return tool_chunks([(tool, arguments)])

    def respond(messages):
        user = next(message["content"] for message in reversed(messages) if message["role"] == "user")
        results = [m["content"] for m in messages if m["role"] == "tool"]
        if user == project_prompt and not results:
            return call("dot_projects", action="create", name="手柄", mode="empty", source=str(directory))
        if user == workflow_prompt:
            if not results:
                return call("edit_workflow", action="inspect", workflow_id="sample", node="writer")
            if len(results) == 1:
                return call("edit_workflow", action="draft", workflow_id="sample", node="writer",
                            role_text=revised_role, base_digest=json.loads(results[0])["baseDigest"])
            if len(results) == 2:
                return call("edit_workflow", action="enable", workflow_id=json.loads(results[1])["id"])
        if user == start_prompt and not results:
            return call("dot_projects", action="maintain", workflow_id=workflow_id,
                        goal="交付手柄操作说明", attachment_ids=[])
        if user == history_prompt and not results:
            return call("dot_projects", action="history", project_id=project_id, run_id=run_id)
        if revised_role in messages[0]["content"]:
            if not results:
                return call("write_artifact", name="guide.md", content="Controller setup guide.")
            return call("report", verdict="PASS", summary="Controller instructions delivered.")
        if results:
            receipts[user] = json.loads(results[-1])
        return call("report", verdict="PASS", summary="已处理本轮请求。")

    manager = RunManager(tmp_path / "runs", builtin, lambda: FakeProvider(respond),
                         extra_workflow_roots=[installed], external_tools_factory=build)
    with _desktop_api(manager) as request:
        def turn(prompt, tool):
            message = json.loads(request("/sessions/dot/messages", {"role": "user", "text": prompt}))
            stream = request("/sessions/dot/reply-stream", {"message_id": message["id"]})
            frames = [json.loads(line[6:]) for line in stream.decode().splitlines() if line.startswith("data: ")]
            assert frames[-1].get("done"), frames[-1]
            results = [frame["event"]["result"] for frame in frames
                       if frame.get("event", {}).get("type") == "tool_result" and frame["event"].get("tool") == tool]
            assert results and all(not result.startswith("错误") for result in results), results
            # Timeline events are excerpts. Read the real result that reached the model.
            return receipts[prompt]

        request("/sessions/dot", {})
        request("/sessions/dot/access", {"access_mode": "full"})
        project_id = turn(project_prompt, "dot_projects")["project_id"]
        assert directory.is_dir()
        workflow_id = turn(workflow_prompt, "edit_workflow")["id"]
        assert workflow_id != "sample" and catalog.get(workflow_id)["enabled"]
        assert json.loads(source.read_bytes()) == original
        started = turn(start_prompt, "dot_projects")
        assert started["project_id"] == project_id and started["workflow_id"] == workflow_id
        run_id = started["id"]
        _wait(manager, started)
        history = turn(history_prompt, "dot_projects")
        assert history["project_id"] == project_id and history["run"]["id"] == run_id
        assert b"Controller instructions delivered." in request(history["final_report_url"])
        guide = next(item for item in history["artifacts"] if item["name"].endswith("guide.md"))
        assert b"Controller setup guide." in request(guide["url"])
