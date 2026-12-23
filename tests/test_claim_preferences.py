"""Prefer a willing specialist without creating assignments or holding up unrelated work."""

import threading
from concurrent.futures import ThreadPoolExecutor

from test_requirement_driven import _dispatch
from test_shared_task_board import _close, _invoke, _publisher, _runtime


def _seats(tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    root = _publisher(rt)
    children = [
        {
            **_dispatch("artifacts"),
            "task": "负责服务与数据、存储接口、状态变化和可读回结果的业务链路。",
            "write_scopes": ["src/Shared"],
        },
        {**_dispatch("other"), "task": "处理用户操作并保存记录。", "write_scopes": ["src/shared/actions.ts"]},
    ]
    response = _invoke(rt, root, "dispatch", pool=["work", "service"], children=children, shared="one contract")
    assert len(rt.workers) == 3, response
    general, specific = list(rt.workers.values())[1:]
    general, specific = sorted((general, specific), key=lambda w: w.template != "work")
    general.status = specific.status = "running"
    return rt, general, specific, response


def _claim(rt, worker, *choices, **kw):
    return _invoke(rt, worker, "board", action="claim", choices=list(choices), **kw)


def _listening(rt, who, monkeypatch):
    entered = threading.Event()
    box = rt._mailbox(who.id)
    original = box.wait

    def wait(cursor, timeout):
        entered.set()
        return original(cursor, timeout)

    monkeypatch.setattr(box, "wait", wait)
    return entered


def test_first_available_fallback_does_not_take_a_specialists_only_choice(tmp_path, monkeypatch):
    rt, general, specific, response = _seats(tmp_path, monkeypatch)
    try:
        assert "共享路径" in response and "shared/actions.ts" in response
        opening = str(rt._initial_messages(general, rt.wf.workers[general.template]))
        assert '"fit":"service"' in opening
        entered = _listening(rt, general, monkeypatch)
        with ThreadPoolExecutor(2) as threads:
            first = threads.submit(_claim, rt, general, "artifacts", "other")
            assert entered.wait(2)
            assert not rt.log.query(type="task_claimed")
            _claim(rt, specific, "artifacts")
            first.result(timeout=2)
        chosen = rt.log.query(type="task_claimed")
        assert len(chosen) == 2
        assert chosen[0]["worker_id"] == specific.id and chosen[0]["work_id"] == "root/artifacts"
        assert chosen[1]["worker_id"] == general.id and chosen[1]["work_id"] == "root/other"
        assert chosen[1]["preference"] == 2 and chosen[1]["yielded_to"] == [specific.id]
        assert chosen[0]["fit"] == "service"
        assert all("work_id" in w.dispatch_preflight for w in (general, specific))
    finally:
        _close(rt)


def test_a_specialist_can_choose_other_work_and_release_the_contender(tmp_path, monkeypatch):
    rt, general, specific, _ = _seats(tmp_path, monkeypatch)
    try:
        entered = _listening(rt, general, monkeypatch)
        with ThreadPoolExecutor(2) as threads:
            first = threads.submit(_claim, rt, general, "artifacts")
            assert entered.wait(2)
            _claim(rt, specific, "other")
            first.result(timeout=2)
        assert general.dispatch_preflight["work_id"] == "root/artifacts"
        assert specific.dispatch_preflight["work_id"] == "root/other"
    finally:
        _close(rt)


def test_timeout_cannot_strand_work_or_manufacture_a_choice(tmp_path, monkeypatch):
    from forchat.workflows import claiming as task_board

    rt, general, specific, _ = _seats(tmp_path, monkeypatch)
    try:
        monkeypatch.setattr(task_board, "CLAIM_WINDOW", 0.05)
        entered = _listening(rt, general, monkeypatch)
        _claim(rt, general, "artifacts")
        assert entered.is_set()
        assert general.dispatch_preflight["work_id"] == "root/artifacts"
        _claim(rt, specific, "artifacts")
        assert "work_id" not in specific.dispatch_preflight
        _claim(rt, specific, "other")
        assert specific.dispatch_preflight["work_id"] == "root/other"
    finally:
        _close(rt)


def test_interrupt_during_arbitration_and_version_conflict_never_grant_a_task(tmp_path, monkeypatch):
    rt, general, specific, _ = _seats(tmp_path, monkeypatch)
    try:
        entered = _listening(rt, general, monkeypatch)
        assert "版本" in _claim(rt, general, "artifacts", revision=2)
        assert not entered.is_set()
        with ThreadPoolExecutor(2) as threads:
            first = threads.submit(_claim, rt, general, "artifacts")
            assert entered.wait(2)
            assert rt.force_stop(general.id)
            assert "停止" in first.result(timeout=2)
        assert not rt.log.query(type="task_claimed")
        _claim(rt, specific, "artifacts")
        assert len(rt.log.query(type="task_claimed")) == 1
    finally:
        _close(rt)


def test_arbitrary_worker_descriptions_drive_fit_without_project_or_role_rules():
    from types import SimpleNamespace

    from forchat.workflows.claiming import capability_fit

    def member(name, text):
        return SimpleNamespace(name=name, description=text, skills=[])

    animal = member("editor", "野生动物迁徙图谱制作")
    author = member("other", "撰写旅行指南，整理词汇")
    card = {"id": "root/map", "task": "为读者制作动物迁徙图谱", "acceptance_cases": []}
    assert capability_fit(card, [author, animal]) == "editor"
    assert not capability_fit(card, [author])
    assert not capability_fit({"id": "root/extra", "task": "X", "acceptance_cases": []}, [author, animal])


def test_no_wait_for_inactive_specialists(tmp_path, monkeypatch):
    rt, general, specific, _ = _seats(tmp_path, monkeypatch)
    try:
        entered = _listening(rt, general, monkeypatch)
        specific.status = "queued"
        _claim(rt, general, "artifacts")
        assert not entered.is_set()
        assert general.dispatch_preflight["work_id"] == "root/artifacts"
    finally:
        _close(rt)


def test_dependent_result_does_not_take_the_only_open_seat_before_a_ready_specialty(tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    root = _publisher(rt)
    try:
        children = [
            {**_dispatch("next"), "after": ["first"]},
            {**_dispatch("first"), "task": "制作可直接操作的整页界面，交付布局和键盘交互，覆盖窄窗。"},
        ]
        reply = _invoke(rt, root, "dispatch", pool=["work", "page"], children=children)
        assert len(rt.workers) == 2, reply
        only = list(rt.workers.values())[-1]
        assert only.template == "page" and "work_id" not in only.dispatch_preflight
        assert not rt.log.query(type="task_claimed")
        _claim(rt, only, "next")
        assert not rt.log.query(type="task_claimed")
        _claim(rt, only, "first")
        assert only.dispatch_preflight["work_id"] == "root/first"
    finally:
        _close(rt)


def test_the_requested_result_outweighs_the_subject_of_its_acceptance_criteria():
    from types import SimpleNamespace

    from forchat.workflows.claiming import capability_fit

    author = SimpleNamespace(name="guide", description="编写操作手册，说明入门流程", skills=[])
    fleet = SimpleNamespace(name="fleet", description="车辆排班和交通路线规划，检查行程与站点", skills=[])
    card = {
        "id": "root/travel-guides",
        "task": "编写操作手册：介绍车辆排班和交通路线规划、行程查询及全部站点。",
        "acceptance_cases": [{"name": "车辆排班和交通路线规划"}],
    }
    assert capability_fit(card, [author, fleet]) == "guide"
    assert capability_fit({**card, "id": "root/extra"}, [author, fleet]) == "guide"
    assert not capability_fit({**card, "id": "root/other", "task": "准备好：交付给用户"}, [author, fleet])


def test_a_short_result_key_is_a_hint_even_in_the_plural():
    from types import SimpleNamespace

    from forchat.workflows.claiming import capability_fit

    poster = SimpleNamespace(name="poster", description="绘图", skills=[])
    gallery = SimpleNamespace(name="gallery", description="整理相册", skills=[])
    card = {"id": "root/festival-posters", "task": "make graphics", "acceptance_cases": []}
    assert capability_fit(card, [poster, gallery]) == "poster"
    assert not capability_fit({**card, "id": "root/imposters"}, [poster, gallery])
