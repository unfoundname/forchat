from __future__ import annotations

import json
from types import SimpleNamespace

from forchat.project_requirements import ProjectRequirements
from forchat.project_retry import save_attempt
from forchat.project_tasks import ProjectTasks
from forchat.session_store import SessionStore


class ScheduledWork:
    def __init__(self):
        self.pending = []

    def submit(self, work):
        self.pending.append(work)

    def finish(self):
        self.pending.pop(0)()


class ExtractionProvider:
    default_model = "fake"

    def __init__(self):
        self.sources = []
        self.fail_call = None

    def stream(self, model, messages, tools=None):
        assert tools is None
        values = json.loads(messages[-1]["content"])
        self.sources.append(values)
        missing_evidence = self.fail_call == len(self.sources)
        answer = json.dumps({"requirements": [
            {"source": entry["source"], "title": "改善默认头像", "description": "为头像配置默认图案",
             "excerpt": "这句不存在" if missing_evidence else entry["text"][:50]}
            for entry in values
        ]}, ensure_ascii=False)
        for part in (answer[:20], answer[20:]):
            yield {"choices": [{"delta": {"content": part}}]}


def service(tmp_path):
    store = SessionStore(tmp_path)
    pool = ScheduledWork()
    provider = ExtractionProvider()
    manager = SimpleNamespace(provider_factory=lambda: provider, _pool=pool)
    manager.project_tasks = ProjectTasks(manager, store)
    store.ensure_projects([{"id": "p-chatter", "name": "潮笺"}, {"id": "p-other", "name": "他项"}])
    return store, manager, pool, provider, ProjectRequirements(manager, store)


def test_extracts_archived_project_user_requirements_with_verified_source(tmp_path):
    store, manager, pool, provider, index = service(tmp_path)
    project = store.create("讨论", "p-chatter", "潮笺")
    other = store.create("讨论", "p-other", "他项")
    dot = store.create("Dot", "dot", "Dot", personal=True)
    message = store.add_message(project["id"], "user", "默认头像应该有一张好看的图案。")
    store.add_message(project["id"], "assistant", "这是我建议的方向")
    store.add_message(other["id"], "user", "另一项目的要求")
    store.add_message(dot["id"], "user", "未关联的 Dot 要求")
    store.archive(project["id"])

    assert index.inventory("p-chatter")["extraction"] == {"status": "idle"}
    assert index.start("p-chatter")["extraction"] == {"status": "running"}
    assert index.start("p-chatter")["extraction"] == {"status": "running"}
    assert len(pool.pending) == 1
    pool.finish()
    assert provider.sources == [[{"source": 1, "text": message["text"]}]]
    payload = index.inventory("p-chatter")
    assert payload["extraction"] == {"status": "done"}
    entry, = payload["requirements"]
    assert entry["status"] == "proposed"
    assert entry["createdAt"] == message["created_at"]
    assert entry["source"] == {"sessionId": project["id"], "messageId": message["id"], "excerpt": message["text"]}
    assert entry["runIds"] == []
    restored = ProjectRequirements(manager, store)
    assert restored.start("p-chatter") == payload
    assert not pool.pending
    store.remove(project["id"])
    assert restored.inventory("p-chatter")["requirements"] == []


def test_confirmed_task_history_reuses_original_run_and_keeps_retry_changes(tmp_path):
    store, manager, _, _, index = service(tmp_path)
    session = store.create("持续更新", "p-chatter", "潮笺")
    dot = store.create("Dot", "dot", "Dot", personal=True)
    source = store.add_message(dot["id"], "user", "默认头像应该有一张好看的图案。")
    run, retry, last = "project-maintenance-first", "project-maintenance-retry", "project-maintenance-last"
    directory = manager.project_tasks._directory("p-chatter")
    provenance = {"session_id": dot["id"], "message_id": source["id"],
                  "requirements": "添加默认头像", "acceptance": "没有自定义头像就显示图案"}
    goal = "最终要求\n添加默认头像\n\n验收条件\n没有自定义头像就显示图案"
    save_attempt(directory, "p-chatter", run, goal, "默认头像", provenance, None)
    revised = goal + "\n\n本轮补充要求：减少留白"
    save_attempt(directory, "p-chatter", retry, revised, "修复 · 默认头像", provenance, run)
    save_attempt(directory, "p-chatter", last, revised + "\n\n本轮补充要求：统一头像大小", "再次执行", provenance, retry)
    store.attach_run(session["id"], run, brief=("默认头像", goal))
    store.attach_run(session["id"], retry, brief=("再次执行", goal))
    store.attach_run(session["id"], last, brief=("再次执行", goal))
    store.attach_run(session["id"], "legacy.run", brief=("旧任务", "调整通知样式"))
    store.add_brief(session["id"], "未使用草稿", "仅供讨论")

    rows = index.inventory("p-chatter")["requirements"]
    assert {item["title"] for item in rows} == {"旧任务", "默认头像", "重试补充要求"}
    task = next(item for item in rows if item["title"] == "默认头像")
    assert task["runIds"] == [run, retry, last]
    assert task["description"] == "添加默认头像"
    assert task["acceptance"] == "没有自定义头像就显示图案"
    assert task["status"] == "confirmed"
    assert task["source"] == {"sessionId": dot["id"], "messageId": source["id"], "excerpt": source["text"]}
    assert {item["description"] for item in rows if item["title"] == "重试补充要求"} == {"减少留白", "统一头像大小"}
    assert index.inventory("p-other")["requirements"] == []


def test_proposals_from_same_message_do_not_share_all_runs(tmp_path):
    store, manager, pool, _, index = service(tmp_path)
    session = store.create("讨论", "p-chatter", "潮笺")
    message = store.add_message(session["id"], "user", "添加默认头像。再增加团队快捷入口。")
    run = "avatar-run"
    goal = "最终要求\n添加默认头像\n\n验收条件\n无头像时显示图案"
    save_attempt(manager.project_tasks._directory("p-chatter"), "p-chatter", run, goal, "头像任务",
                 {"session_id": session["id"], "message_id": message["id"]}, None)
    store.attach_run(session["id"], run, brief=("头像任务", goal))

    def response(model, messages, tools):
        entries = [{"source": 1, "title": title, "description": title, "excerpt": title}
                   for title in ("添加默认头像", "增加团队快捷入口")]
        yield {"choices": [{"delta": {"content": json.dumps({"requirements": entries}, ensure_ascii=False)}}]}

    manager.provider_factory = lambda: SimpleNamespace(stream=response)
    index.start("p-chatter")
    pool.finish()
    records = {row["title"]: row["runIds"] for row in index.inventory("p-chatter")["requirements"]}
    assert records == {"添加默认头像": [run], "增加团队快捷入口": [], "头像任务": [run]}


def test_invalid_quote_fails_without_losing_completed_batches(tmp_path):
    store, _, pool, provider, index = service(tmp_path)
    session = store.create("讨论", "p-chatter", "潮笺")
    for number in range(5):
        store.add_message(session["id"], "user", str(number) + "默认头像" * 999)
    provider.fail_call = 2
    index.start("p-chatter")
    pool.finish()
    partial = index.inventory("p-chatter")
    assert partial["extraction"]["status"] == "failed"
    assert len(partial["requirements"]) == 4
    provider.fail_call = None
    index.start("p-chatter")
    pool.finish()
    assert provider.sources[2] == provider.sources[1]
    finished = index.inventory("p-chatter")
    assert finished["extraction"] == {"status": "done"}
    assert len(finished["requirements"]) == 5
