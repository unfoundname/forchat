"""Project runs see scoped, frozen memory without copying it into a deliverable."""
import json
import time
from pathlib import Path

from forchat.memory_store import MemoryStore, project_scope
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.run_definition import load_definition
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build


def test_project_run_memory_is_scoped_and_available_after_rebuild(tmp_path):
    folder = tmp_path / "project-maintenance"
    folder.mkdir()
    (folder / "workflow.json").write_text(json.dumps({
        "name": folder.name, "entry": "lead", "limits": {"shared_workspace": True},
        "workers": {
            "lead": {"role": "Lead.", "tools": ["read", "spawn", "report"],
                     "can_spawn": ["review"], "required_review": "review"},
            "review": {"role": "Review the evidence.", "tools": ["report"]},
        },
    }), encoding="utf-8")
    (folder / "docs").mkdir()
    (folder / "MEMORY.md").write_text("[复核](docs/review.md) [外部](../outside.md)", encoding="utf-8")
    (folder / "docs" / "review.md").write_text("唯一工作流资料", encoding="utf-8")
    (tmp_path / "outside.md").write_text("不可越界获取的内容", encoding="utf-8")
    source = tmp_path / "source"
    source.mkdir()
    (source / "AGENTS.md").write_text("项目入口说明", encoding="utf-8")
    sessions = SessionStore(tmp_path / "sessions")
    project = sessions.create_project("测试项目")
    other = sessions.create_project("其他项目")
    profile = MemoryStore(sessions.root)
    scope = project_scope(project["id"])
    note = profile.save(scope, "稳定约定", "该项目的冻结约定")
    personal = profile.save("personal", "私人偏好", "不可跨项目获取的个人记忆")
    unrelated = profile.save(project_scope(other["id"]), "其他约定", "不可跨项目获取的记忆")
    report = tool_chunks([("report", {"verdict": "PASS", "summary": "Verified."})])
    responder = TemplateResponder({
        "lead": [tool_chunks([
            ("memory", {"action": "read", "scope": scope, "id": note["id"]}),
            ("memory", {"action": "read", "scope": "personal", "id": personal["id"]}),
            ("memory", {"action": "read", "scope": project_scope(other["id"]), "id": unrelated["id"]}),
            ("memory", {"action": "search", "scope": "workflow", "query": "唯一"}),
            ("read", {"path": "AGENTS.md"}),
        ]), tool_chunks([("spawn", {"template": "review", "task": "Check results.", "wait": True})]), report],
        "review": [report],
    })
    provider = FakeProvider(responder)
    manager = RunManager(tmp_path / "runs", tmp_path, lambda: provider, external_tools_factory=build)
    tasks = ProjectTasks(manager, sessions)
    tasks.bind(project["id"], str(source))
    run = tasks.submit(project["id"], "Test scoped project references.")
    deadline = time.monotonic() + 8
    while manager.status(run["id"]).get("alive") and time.monotonic() < deadline:
        time.sleep(0.02)
    assert manager.status(run["id"])["status"] == "done"
    observed = json.dumps(provider.seen, ensure_ascii=False)
    assert "该项目的冻结约定" in observed and "项目入口说明" in observed and "docs/review.md" in observed
    assert all(marker not in observed for marker in ("不可跨项目获取", "不可越界获取"))
    assert all("该项目的冻结约定" not in messages[0]["content"] for messages in provider.seen)

    run_dir = Path(run["run_dir"])
    snapshot, _ = tasks.accepted_version(project["id"], run["id"])
    assert sorted(path.name for path in snapshot.iterdir()) == ["AGENTS.md"]
    profile.save(scope, "稳定约定", "后来更新的约定", id=note["id"])
    (folder / "docs" / "review.md").write_text("后来更新的工作流资料", encoding="utf-8")
    rebuilt = manager._build_runtime(load_definition(run_dir / "workflow.json"), run_dir)
    try:
        _, invoke = rebuilt.external["memory"]
        frozen = json.loads(invoke(json.dumps({"action": "read", "scope": scope, "id": note["id"]})))
        assert frozen["text"] == "该项目的冻结约定"
        results = json.loads(invoke(json.dumps({"action": "search", "scope": "workflow", "query": "唯一"})))
        document, = results["entries"]
        guide = json.loads(invoke(json.dumps({"action": "read", "scope": "workflow", "id": document["id"]})))
        assert guide["text"] == "唯一工作流资料"
        roots = json.loads(invoke(json.dumps({"action": "search", "scope": "workflow", "query": "MEMORY.md"})))
        entry, = roots["entries"]
        index = json.loads(invoke(json.dumps({"action": "read", "scope": "workflow", "id": entry["id"]})))
        assert f"[复核]({document['id']}.md)" in index["text"]
        assert "没有" in invoke(json.dumps({"action": "save", "scope": scope, "title": "错误", "text": "拒绝写入"},
                                         ensure_ascii=False))
    finally:
        manager._close_runtime_job(rebuilt)
        rebuilt.scheduler.shutdown()
        rebuilt.log.close()
