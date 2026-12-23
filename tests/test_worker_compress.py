"""Verify range compression at the provider, transcript and archive boundaries."""
import json
from copy import deepcopy

import pytest

from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def run_worker(tmp_path, turns, *, provider=None, **options):
    workspace = RunWorkspace.at(tmp_path / "project")
    for letter in "abcd":
        (workspace.root / letter).write_text(f"unique-{letter} " * 140, encoding="utf8")
    tools = build()
    wf = WorkflowDef.from_dict({
        "name": "context", "entry": "reader", "version": 1, "limits": {"shared_workspace": True},
        "workers": {"reader": {"role": "Read files.", "tools": ["read", "report"], "explicit_tools": True}},
    }, tmp_path, known_tools=set(tools))
    requests = []

    class Capture(FakeProvider):
        def stream(self, model, messages, tools=None):
            requests.append(deepcopy((messages, tools)))
            yield from super().stream(model, messages, tools)

    steps = [tool_chunks(chunk) for chunk in turns]
    rt = Runtime(wf, Capture(provider or steps), tmp_path / "run", external_tools=tools,
                 workspace=workspace, **options)
    try:
        owner = rt.start("Compare the original records")
    finally:
        rt.log.close()
    return rt, owner, requests


def read_files(*names):
    return [("read", {"path": name}) for name in names]


def fold(*ranges):
    return [("compress", {"ranges": [{"start": a, "end": b, "summary": title} for a, b, title in ranges]})]


def finish():
    return [("report", {"summary": "done", "verdict": "PASS"})]


def test_compress_is_available_from_launch_and_keeps_whole_multi_call_groups(tmp_path):
    rt, worker, history = run_worker(tmp_path, [
        read_files("a", "b"), read_files("c"), read_files("d"),
        fold((1, 1, "first two files"), (3, 3, "file D complete")), finish(),
    ])
    assert worker.report.verdict == "PASS"
    assert len(history) == 5
    first, tools = history[0]
    assert [s["function"]["name"] for s in tools].count("compress") == 1
    assert all(msg[0] == first[0] and specs == tools for msg, specs in history)
    active = history[-1][0]
    assert first[:2] == active[:2]
    body = json.dumps(active)
    assert "unique-c" in body and all(f"unique-{c}" not in body for c in "abd")
    assert body.index("first two files") < body.index("unique-c") < body.index("file D complete")
    assert [m["role"] for m in active[-2:]] == ["assistant", "tool"]
    assert "错误" not in active[-1]["content"]
    event, = rt.log.query(type="context_compacted")
    archived = json.loads((rt.dir / event["archive"]).read_bytes())
    assert event["summary_source"] == "worker"
    assert archived["messages"] == history[3][0][2:5] + history[3][0][7:9]
    assert event["tool_pairs"] == 3
    assert not rt.log.query(type="tool_history_sanitized")
    assert len(rt.log.query(type="worker_usage")) == 5


def exercise_selective_compression(tmp_path):
    # A small session never triggers the size fallback. The worker must be able
    # to retire only its chosen data while keeping the newer result intact.
    rt, worker, history = run_worker(tmp_path, [
        read_files("a"), read_files("b"), [("compress", {})], fold((1, 1, "A done")),
        [("compress", {})], fold((2, 2, "B done")), [("compress", {"archive": 1})], finish(),
    ])
    assert worker.report.verdict == "PASS"
    before = json.dumps(history[3][0])
    assert "unique-a" in before and "unique-b" in before
    between = json.dumps(history[5][0])
    assert "unique-a" not in between and "unique-b" in between
    after = json.dumps(history[6][0])
    assert "unique-b" not in after and "A done" in after and "B done" in after
    assert "unique-a" in history[-1][0][-1]["content"]
    assert [e["ranges"][0]["refs"] for e in rt.log.query(type="context_compacted")] == [[1], [2]]


@pytest.mark.parametrize("bad", [
    [(1, 2, "first"), (2, 2, "overlap")],
    [(1, 1, "ok"), (3, 3, "in flight")],
    [(True, 1, "invalid")], [(2, 1, "reversed")], [(1, 1, "  ")],
])
def test_invalid_batch_never_partially_changes_history(tmp_path, bad):
    rt, worker, history = run_worker(tmp_path, [read_files("a"), read_files("b"), fold(*bad), finish()])
    assert worker.report.verdict == "PASS" and not rt.log.query(type="context_compacted")
    assert history[-1][0][-1]["content"].startswith("错误")
    assert history[-1][0][:-2] == history[-2][0]
    assert not (rt.dir / "compacted").exists()


def test_growth_notice_tracks_window_not_fixed_input_and_fires_once_per_pressure_period(tmp_path):
    rt, worker, _ = run_worker(tmp_path, [finish()])
    messages = chat_images()
    window = 1_048_576
    initial = deepcopy(messages)
    for tokens, chars in [(72_142, 200_256), (84_482, 261_235), (314_572, 1_300_000)]:
        worker.last_prompt_tokens = tokens
        for limit in (0, window * 4):
            rt._suggest_compression(worker, messages, chars, limit)
            assert messages == initial
    # The provider can see pressure even when a character estimate undercounts.
    worker.last_prompt_tokens = 314_573
    rt._suggest_compression(worker, messages, 500_000, window * 4)
    assert "可压缩交互编号" in messages[-1]["content"]
    messages.extend(chat_images()[2:])
    size = len(messages)
    rt._suggest_compression(worker, messages, 600_000, window * 4)
    assert len(messages) == size
    worker.last_prompt_tokens = 20_000
    rt._suggest_compression(worker, messages, 70_000, window * 4)
    worker.last_prompt_tokens = 0
    rt._suggest_compression(worker, messages, 1_300_000, window * 4)
    assert len(messages) == size  # A measurement oscillation must not repeat a visible menu.
    worker.compression["transient"].clear()  # A successful cut retires the old notice.
    rt._suggest_compression(worker, messages, 70_000, window * 4)
    rt._suggest_compression(worker, messages, 1_300_000, window * 4)
    assert len(messages) == size + 1


def test_growth_notice_is_optional_and_auto_compacts_as_a_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCHAT_CONTEXT_CHARS", "45000")
    monkeypatch.setenv("FORCHAT_COMPACT_LLM", "0")
    rt, worker, requests = run_worker(tmp_path, [read_files("a", "b") for _ in range(20)] + [finish()])
    assert worker.report.verdict == "PASS"
    assert any("可压缩交互编号" in str(m.get("content")) for msg, _ in requests for m in msg if m["role"] == "user")
    folds = rt.log.query(type="context_compacted")
    assert folds and all(x["tool_pairs"] > 0 and x["summary_source"] == "digest" for x in folds)
    assert all(e["archive_sha256"] and e["archive_id"] for e in folds)
    assert not rt.log.query(type="tool_history_sanitized")
    assert len({e["tools_sha256"] for e in rt.log.query(type="round_start")}) == 1


def chat_images():
    from forchat.primitives.runtime_images import PIN_NOTICE, image_fingerprint
    messages = [{"role": "system", "content": "behavior"}, {"role": "user", "content": "task"}]
    for name in ("fixed", "old", "required", "pinned", "latest"):
        call = {"id": name, "function": {"name": "browser", "arguments": "{}"}}
        label = "固定参考图" if name == "fixed" else "截图"
        messages.extend([
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": name, "content": "result " * 100},
            {"role": "user", "content": [
                {"type": "text", "text": f"（{label} {name}.png）"},
                {"type": "image_url", "image_url": {"url": name}},
            ]},
        ])
    messages.append({"role": "user", "content": PIN_NOTICE + image_fingerprint(("pinned",))})
    messages.append({"role": "user", "content": "Host update: preserve this."})
    return messages


def test_old_screenshot_follows_selected_result_without_losing_visual_evidence(tmp_path):
    from forchat.primitives.runtime_images import has_image, image_urls
    rt, worker, _ = run_worker(tmp_path, [finish()])
    worker.dispatch_preflight = {"acceptance_cases": [{"required_image": ".screenshots/required.png"}]}
    messages = chat_images()
    original = deepcopy(messages)
    reply = rt._tool_compress(worker, None, fold((1, 5, "Done checking pages"))[0][1], messages=messages)
    assert "已压缩" in reply
    assert [image_urls(m)[0] for m in messages if has_image(m)] == ["fixed", "required", "pinned", "latest"]
    assert messages[-1] == original[-1]
    event, = rt.log.query(type="context_compacted")
    saved = json.loads((rt.dir / event["archive"]).read_bytes())["messages"]
    assert original[7] in saved and len(saved) == 11
    assert event["tool_pairs"] == 5 and event["images"] == 1


def test_auto_failure_leaves_images_and_conversation_untouched(tmp_path, monkeypatch):
    rt, worker, _ = run_worker(tmp_path, [finish()])
    messages = chat_images()
    before = deepcopy(messages)
    monkeypatch.setenv("FORCHAT_MAX_IMAGES", "2")
    monkeypatch.setenv("FORCHAT_CONTEXT_MESSAGES", "9")
    monkeypatch.setenv("FORCHAT_COMPACT_LLM", "0")
    (rt.dir / "compacted").write_bytes(b"invalid")
    rt._trim_context(worker, messages)
    assert messages == before and not rt.log.query(type="context_compacted")
    assert not rt.log.query(type="image_context_pruned")
    assert rt.log.query(type="compact_archive_failed")


def test_reload_retains_numbering_and_private_paged_archive(tmp_path):
    from forchat.primitives.context_archive import read_archive
    from forchat.primitives.context_ranges import exchanges
    from forchat.secrets_runtime import secret_scope
    rt, worker, _ = run_worker(tmp_path, [read_files("a"), read_files("b"), fold((1, 1, "A done")), finish()])
    state = rt.load_worker_state(worker.id)
    holder = deepcopy(worker)
    holder.compression.clear()
    holder.restore_execution_state(state["execution"])
    assert [g.ref for g in exchanges(state["messages"], holder.compression)] == [2, 3, 4]
    other = deepcopy(holder)
    other.id = "n002-reader"
    with pytest.raises(ValueError):
        read_archive(rt, other, {"archive": 1})
    with secret_scope({"EXAMPLE": "unique-a"}):
        result = read_archive(rt, holder, {"archive": 1})
        assert "unique-a" not in result and "redacted" in result
    target = rt.dir / rt.log.query(type="context_compacted")[0]["archive"]
    target.write_bytes(target.read_bytes().replace(b"unique-a", b"tampered"))
    with pytest.raises(ValueError, match="已变化"):
        read_archive(rt, holder, {"archive": 1})


def test_retired_capture_and_obsolete_menus_do_not_accumulate(tmp_path):
    from forchat.primitives.runtime_images import has_image, image_urls
    rt, worker, _ = run_worker(tmp_path, [finish()])
    messages = chat_images()
    worker.last_prompt_tokens = 100000
    rt._suggest_compression(worker, messages, 24000, 36000)
    assert "可压缩交互编号" in messages[-1]["content"]
    rt._tool_compress(worker, None, fold((1, 5, "Done checking pages"))[0][1], messages=messages)
    assert all("可压缩交互编号" not in str(m["content"]) for m in messages if m["role"] == "user")
    host_update = {"role": "user", "content": "Actual user instruction"}
    messages.append(host_update)
    newest = chat_images()[5:8]
    newest[-1]["content"][1]["image_url"]["url"] = "fresh"
    messages.extend(newest)
    rt._tool_compress(worker, None, fold((6, 6, "Rechecked"))[0][1], messages=messages)
    assert [image_urls(m)[0] for m in messages if has_image(m)] == ["fixed", "pinned", "fresh"]
    assert host_update in messages
    archived = [json.loads((rt.dir / e["archive"]).read_bytes())["messages"]
                for e in rt.log.query(type="context_compacted")]
    assert {image_urls(m)[0] for group in archived for m in group if has_image(m)} == {"old", "required", "latest"}


def test_restart_and_malformed_history_do_not_reassign_retired_numbers(tmp_path):
    from forchat.primitives.context_ranges import exchanges, sanitize_tool_messages
    from forchat.workflows.runtime_updates import restart_messages
    rt, worker, _ = run_worker(tmp_path, [finish()])
    messages = chat_images()
    rt._tool_compress(worker, None, fold((1, 2, "first sites"))[0][1], messages=messages)
    del messages[next(i for i,m in enumerate(messages) if m.get("tool_call_id") == "pinned")]
    assert sanitize_tool_messages(messages, worker.compression) == 1
    assert [g.ref for g in exchanges(messages, worker.compression)] == [3, 5]
    fresh = restart_messages(rt, worker, messages)
    fresh.extend(chat_images()[2:5])
    assert [g.ref for g in exchanges(fresh, worker.compression)] == [6]
    assert worker.compression["archive"] == 1


def test_unknown_tool_rejection_is_paired_in_journal_and_archive(tmp_path):
    from forchat.run_report import _read_tools

    rt, worker, _ = run_worker(tmp_path, [[("grep", {"pattern": "absent"})],
                                           fold((1, 1, "No grant")), finish()])
    assert worker.report.verdict == "PASS"
    denied, = rt.log.query(type="tool_rejected")
    assert denied["reason"] == "not_in_whitelist"
    records = [t for t in rt.log.iter_events("tools") if t.get("tool") == "grep"
               and t.get("tool_call_id") == denied["tool_call_id"]]
    assert [t["type"] for t in records] == ["tool_call"]
    rows, missing = _read_tools(rt.dir)
    assert not missing
    assert [r["outcome"] for r in rows if r["tool"] == "grep"] == ["denied"]
    event, = rt.log.query(type="context_compacted")
    assert event["tool_pairs"] == 1
    assert json.loads((rt.dir / event["archive"]).read_bytes())["messages"][1]["content"] == denied["detail"]


def test_compaction_reminds_coordinator_of_frozen_checks_without_claiming_a_pass(tmp_path, monkeypatch):
    from test_requirement_plan import _workflow

    from forchat.primitives import WorkerInstance
    rt = Runtime(_workflow(), FakeProvider([]), tmp_path / "rt", external_tools=build())
    root = WorkerInstance("n001-root", "root", "deliver")
    root.check_scope = {"checks": [{"script": "qa.py"}, {"script": "qa2.py"}]}
    root.report_draft = {"problem": "missing observation"}
    tpl = rt.wf.workers[root.template]
    try:
        messages = rt._initial_messages(root, tpl)
        messages.append({"role": "assistant", "content": "long " * 250})
        receipt = rt._tool_compress(root, tpl, fold((1, 1, "checked documentation"))[0][1], messages=messages)
        assert "run_checks({})" in receipt and "2 项" in receipt and "missing observation" in receipt
        assert not root.check_receipt and not root.checks_passed and not root.report
        monkeypatch.setenv("FORCHAT_CONTEXT_MESSAGES", "8")
        monkeypatch.setenv("FORCHAT_COMPACT_LLM", "0")
        messages.extend({"role": "assistant", "content": "next task " * 50} for _ in range(10))
        rt._trim_context(root, messages)
        assert any("run_checks({})" in str(m.get("content", "")) and "2 项" in str(m.get("content", ""))
                   for m in messages[2:])
        assert not root.check_receipt and not root.checks_passed and not root.report
    finally:
        rt.log.close()


def test_archive_pages_restore_visible_content_and_never_expose_private_fields(tmp_path):
    import re

    from forchat.primitives.context_archive import read_archive
    from forchat.text import TOOL_RESULT_CONTEXT_CHARS

    rt, worker, _ = run_worker(tmp_path, [finish()])
    big = "分段原文" * TOOL_RESULT_CONTEXT_CHARS + " final result"
    messages = chat_images()
    messages[5]["reasoning_content"] = "private-value"
    messages[6]["content"] = big
    messages[7]["content"][1]["image_url"]["url"] = "data:image/png;base64,KEEP-ON-DISK"
    result = rt._tool_compress(worker, None, fold((2, 2, "used this result"))[0][1], messages=messages)
    assert "已压缩" in result
    event, = rt.log.query(type="context_compacted")
    original = json.loads((rt.dir / event["archive"]).read_bytes())["messages"]
    assert original[0]["reasoning_content"] == "private-value" and "KEEP-ON-DISK" in str(original[2])
    offset = 0
    pages = []
    while True:
        page = read_archive(rt, worker, {"archive": 1, "offset": offset})
        assert len(page) <= TOOL_RESULT_CONTEXT_CHARS
        head, _, chunk = page.partition("\n")
        pages.append(chunk)
        offset += len(chunk)
        if "已到末尾" in head:
            break
        assert int(re.search(r"offset=(\d+)", head)[1]) == offset
    viewed = "".join(pages)
    assert big in viewed and "private-value" not in viewed and "KEEP-ON-DISK" not in viewed
    with pytest.raises(ValueError):
        read_archive(rt, worker, {"archive": 1, "offset": offset})
    for args in ({"archive": 1, "offset": -1}, {"archive": 1, "ranges": []}, {"archive": "../1"}):
        with pytest.raises(ValueError):
            read_archive(rt, worker, args)


def test_archive_ref_reads_only_one_complete_multi_call_exchange(tmp_path):
    rt, worker, history = run_worker(tmp_path, [
        read_files("a"), read_files("b", "c"), read_files("d"),
        fold((1, 2, "A through C recorded"), (3, 3, "D done")),
        [("compress", {"archive": 1, "ref": 2})], [("compress", {"archive": 1, "ref": 4})], finish(),
    ])
    assert worker.report.verdict == "PASS"
    reply = history[-2][0][-1]["content"]
    assert "unique-b" in reply and "unique-c" in reply
    assert "unique-a" not in reply and "unique-d" not in reply
    assert reply.count('"tool_call_id"') == 2
    assert history[-1][0][-1]["content"].startswith("错误")
    assert len(rt.log.query(type="context_compacted")) == 1
    assert len({t["tools_sha256"] for t in rt.log.query(type="round_start")}) == 1
