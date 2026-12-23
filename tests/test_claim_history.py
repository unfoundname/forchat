"""Claim arbitration uses only comparable, frozen outcomes and still requires a choice."""

from types import SimpleNamespace

from test_requirement_plan import _workflow
from test_run_diagnostics import begin, end, event, fold, usage
from test_shared_task_board import _close, _runtime

from forchat.run_audit import record_limits
from forchat.run_continuation import resource_options
from forchat.worker_models import history_for_templates
from forchat.worker_performance import performance, template_keys


def completed(definition, outcome="PASS", provider=None, *, visual=False, review=None):
    cases = [{"name": "private previous goal", **({"required_image": True} if visual else {})}]
    receipt = {"input": 19, "output": 21, "currency": "CNY", "cost": 0.4}
    events = [
        *begin("one", 10, "work", task="private prior task", dispatch_preflight={"acceptance_cases": cases}),
        usage("one", 12, receipt=receipt, provider_id=provider),
    ]
    if review:
        events += [
            *begin(
                "qa", 13, "reviewer", parent="one", dispatch_preflight={"review_parent": {"template": "work"}}
            ),
            usage("qa", 14, receipt=receipt, provider_id=provider),
            *end("qa", 16, review),
        ]
    state = fold(*events, *end("one", 25, outcome), event("run_finished", 26, status="done"))
    state["templates"] = template_keys(definition.to_dict())
    return state


class History:
    def __init__(self, **states):
        self.states = states

    def profiles(self, definition, *, model, exclude):
        remaining = {k: data for k, data in self.states.items() if k != exclude}
        return {"templates": performance(remaining, definition, model)}


def test_history_is_scoped_excludes_self_and_survives_resume_without_reloading(tmp_path):
    rt = _runtime(tmp_path)
    wf = rt.wf
    try:
        data = History(
            first=completed(wf),
            again=completed(wf, "FAIL", review="FAIL"),
            image=completed(wf, visual=True),
            other_model=completed(wf, provider="openai"),
            changed=completed(wf),
            open=completed(wf),
            current=completed(wf),
        )
        data.states["changed"]["templates"]["work"] = "different-definition"
        data.states["open"]["finished"] = False
        notes, history = history_for_templates(data, wf, "current", "sample", None)
        assert "样本3" in notes["work"]
        group = history["sample"]["work"]
        assert group["single"] == {
            "samples": 2,
            "runs": 2,
            "first_passed": 1,
            "final_passed": 1,
            "reviewed": 1,
            "review_passed": 0,
            "repairs": 0,
        }
        assert group["visual"]["samples"] == 1 and group["visual"]["reviewed"] == 0
        assert "private" not in str((notes, history))
        rt.claim_history, rt.template_history = history, notes
        record_limits(rt, memory_mb=None, run_memory_mb=None, run_cpu_seconds=None, run_disk_mb=None)
        options = resource_options(rt.log.read(), wf, None)
        assert options["claim_history"] == history and options["template_history"] == notes
        assert resource_options([], wf, None)["claim_history"] == {}
    finally:
        _close(rt)


def test_overrides_use_their_own_provider_and_model_results_not_the_default():
    wf = _workflow()
    states = History(
        good=completed(wf), bad=completed(wf, "FAIL", "openai"), other=completed(wf, "FAIL", "addon")
    )
    bindings = {
        name + ":sample": SimpleNamespace(key=name + ":sample", provider_id=name, model="sample")
        for name in ("deepseek", "openai", "addon")
    }
    routes = SimpleNamespace(routes=bindings, select=lambda _: bindings["deepseek:sample"])
    notes, history = history_for_templates(states, wf, "next", "sample", routes)
    assert "首轮交付通过1/1" in notes["work"]
    assert set(history) == set(bindings)
    assert history["deepseek:sample"]["work"]["single"]["samples"] == 1
    assert history["openai:sample"]["work"]["single"]["final_passed"] == 0
    assert history["addon:sample"]["work"]["single"]["final_passed"] == 0


def profile(passed, *, n=8, reviewed=0, approval=0, repairs=0):
    return {
        "samples": n,
        "runs": n,
        "first_passed": passed,
        "final_passed": passed,
        "reviewed": reviewed,
        "review_passed": approval,
        "repairs": repairs,
    }


def test_history_breaks_a_keyword_tie_without_reassigning_or_exposing_a_different_scope(tmp_path, monkeypatch):
    import json
    from concurrent.futures import ThreadPoolExecutor

    from test_claim_preferences import _claim, _listening
    from test_requirement_driven import _dispatch
    from test_shared_task_board import _invoke, _publisher

    from forchat.workflows.claiming import listing

    rt = _runtime(tmp_path)
    monkeypatch.setattr(rt, "_submit", lambda worker: None)
    try:
        root = _publisher(rt)
        rt.model = "sample"
        rt.claim_history = {
            "sample": {
                "work": {"single": profile(8), "visual": profile(0)},
                "service": {"single": profile(0), "visual": profile(8)},
            },
            "unrelated": {"work": {"single": profile(0)}},
        }
        # Both templates have the very same capabilities for this example.
        for name in ("work", "service"):
            monkeypatch.setattr(rt.wf.workers[name], "description", "prepare archive inventory")
        children = [{**_dispatch(key), "task": "prepare archive inventory"} for key in ("first", "second")]
        _invoke(rt, root, "dispatch", pool=["service", "work"], children=children)
        slow, strong = list(rt.workers.values())[1:]
        slow.status = strong.status = "running"
        choices = json.loads(listing(rt, slow, initial=True)[0])
        assert choices[0]["fit"] == "work"
        assert not rt.log.query(type="task_claimed")
        entered = _listening(rt, slow, monkeypatch)
        with ThreadPoolExecutor(2) as pool:
            attempt = pool.submit(_claim, rt, slow, "first", "second")
            assert entered.wait(2)
            _claim(rt, strong, "first")
            attempt.result(timeout=2)
        accepted, fallback = rt.log.query(type="task_claimed")
        assert accepted["worker_id"] == strong.id and accepted["work_id"] == "root/first"
        assert accepted["fit_history"]["category"] == "single"
        assert {c["samples"] for c in accepted["fit_history"]["candidates"]} == {8}
        assert fallback["worker_id"] == slow.id and fallback["preference"] == 2
    finally:
        _close(rt)


def board_history(values, *, visual=False):
    slots = [{"template": name} for name in values]
    templates = {
        name: SimpleNamespace(name=name, description="prepare archive inventory", skills=()) for name in values
    }
    card = {
        "id": "root/one",
        "batch": "round",
        "task": "prepare archive inventory",
        "acceptance_cases": [{"name": "saved", "required_image": visual}],
    }
    rt = SimpleNamespace(
        wf=SimpleNamespace(workers=templates),
        _board=SimpleNamespace(batches={"round": {"pool": slots}}),
        claim_history={"sample": {key: {"single": p} for key, p in values.items()}},
        model="sample",
    )
    return rt, card


def test_no_spurious_specialist_from_one_sample_unrelated_scope_or_invalid_record():
    from forchat.workflows.claiming import card_fit

    rt, card = board_history({"a": profile(1, n=1), "b": profile(0, n=1)})
    assert not card_fit(rt, card).template
    rt, card = board_history({"a": profile(8), "b": profile(0)}, visual=True)
    fit = card_fit(rt, card)
    assert not fit.template and not fit.history
    rt, card = board_history({"a": profile(100), "b": {"samples": -1}})
    assert not card_fit(rt, card).template
    rt, card = board_history({"a": profile(8), "b": profile(0)})
    assert not card_fit(rt, {**card, "task": "draw house plans"}).template


def test_independent_review_and_real_repairs_can_break_close_matches():
    from forchat.workflows.claiming import card_fit

    rt, card = board_history({"a": profile(8, reviewed=8), "b": profile(8, reviewed=8, approval=8)})
    assert card_fit(rt, card).template == "b"
    rt, card = board_history({"a": profile(8), "b": profile(7, repairs=2)})
    assert card_fit(rt, card).template == "a"
    rt, card = board_history({"a": profile(8), "b": profile(7)})
    assert not card_fit(rt, card).template
    # A missing review has zero weight even when a peer has neutral review data.
    rt, card = board_history({"a": profile(8), "b": profile(8, reviewed=8, approval=4)})
    assert not card_fit(rt, card).template


def test_same_template_model_override_guides_invitation_and_only_the_right_active_peer_can_hold_it():
    from forchat.workflows.board_dispatch import _invitations
    from forchat.workflows.claiming import _contenders, card_fit

    rt, card = board_history({"work": profile(0)})
    rt.claim_history["other"] = {"work": {"single": profile(8)}}
    rt.worker_models = SimpleNamespace(select=lambda _, model: SimpleNamespace(key=model or "sample"))
    post = rt._board.batches["round"]
    post["pool"].append({"template": "work", "model": "other"})
    rt.max_workers = 2
    rt._active_worker_count = lambda: 1
    fit = card_fit(rt, card)
    assert fit.template == "work" and fit.model == "other"
    assert _invitations(rt, post, [card], [], set(), 1)[0][0] == 1
    rt.workers = {
        key: SimpleNamespace(
            id=key,
            template="work",
            status="running",
            dispatch_preflight={"board_batch": "round", "model_choice": key},
        )
        for key in ("sample", "other")
    }
    rt.scheduler = SimpleNamespace(max_concurrent=2)
    rt._waiting_claims = {}
    rt._worker_interrupt_reason = lambda w: None
    first, second = rt.workers.values()
    assert _contenders(rt, first, "round", fit) == [second]
    assert not _contenders(rt, second, "round", fit)
    second.status = "queued"
    assert not _contenders(rt, first, "round", fit)


def test_a_few_generic_successes_do_not_erase_strong_affinity_or_turn_one_word_into_a_match():
    from forchat.workflows.claiming import card_fit

    rt, card = board_history({"designer": profile(1, n=1), "general": {**profile(2, n=3), "runs": 1}})
    rt.wf.workers["designer"].description = "form card layout"
    rt.wf.workers["general"].description = "store data record"
    assert card_fit(rt, {**card, "task": "form card layout store"}).template == "designer"
    assert not card_fit(rt, {**card, "task": "store diagrams"}).template


def test_real_runtime_uses_frozen_template_identity_even_with_local_guide_and_restores_same_snapshot(tmp_path):
    from forchat.providers import FakeProvider
    from forchat.server_manager import RunManager
    from forchat.tool_bridge import build
    from forchat.worktree import initialize_snapshot_repository

    wf = _workflow()
    manager = RunManager(
        tmp_path / "runs", tmp_path / "workflows", lambda: FakeProvider([]), external_tools_factory=build
    )
    run_dir = manager.runs_root / "current"
    work = run_dir / "workspace"
    work.mkdir(parents=True)
    (work / "AGENTS.md").write_text("Project guide", encoding="utf8")
    initialize_snapshot_repository(work)
    manager.run_insights = History(one=completed(wf), two=completed(wf), current=completed(wf))
    rt = manager._build_runtime(wf, run_dir, model="sample")
    try:
        assert "AGENTS.md" in rt.wf.workers["work"].role
        assert rt.claim_history["sample"]["work"]["single"]["samples"] == 2
        original = rt.claim_history
        options = resource_options(rt.log.read(), wf, None)
    finally:
        _close(rt)
        manager._close_runtime_job(rt)

    manager.run_insights = History(later=completed(wf, "FAIL"))
    restored = manager._build_runtime(wf, run_dir, model="sample", **options)
    try:
        assert restored.claim_history == original
    finally:
        _close(restored)
        manager._close_runtime_job(restored)


def test_completed_run_becomes_available_before_next_dispatch_without_opening_the_diagnostics_view(
    tmp_path, monkeypatch
):
    from pathlib import Path

    from test_server import _manager, _wait_done

    from forchat.providers import FakeProvider, tool_chunks
    from forchat.run_definition import load_definition
    from forchat.run_insights import RunInsights

    monkeypatch.setenv("FORCHAT_MODEL", "fake")
    manager = _manager(tmp_path)
    chunks = tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])
    chunks[-1]["usage"]["prompt_tokens"] = 50
    manager.provider_factory = lambda: FakeProvider([chunks])
    manager.run_insights = RunInsights(manager, SimpleNamespace())
    # Simulate a valid warm index between scheduled background scans.
    monkeypatch.setattr(manager.run_insights, "_request_scan", lambda: None)
    started = manager.start("minimal", "history")
    assert _wait_done(manager, started["id"])["status"] == "done"
    wf = load_definition(Path(started["run_dir"]) / "workflow.json", run_snapshot=True)
    records = manager.run_insights.profiles(wf, model="fake", exclude="next")
    assert records["templates"]["root"]["samples"] == 1
