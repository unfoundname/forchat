"""能力工具与安全自检：registry 工具、policy、provider 映射、工具桥。

    python tests/test_tools.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import MINIMAL, run, tmpdir

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


def test_ordered_edits_are_atomic():
    from forchat.isolation import workspace_scope
    from forchat.tools.edit_file import edit_file

    directory = tmpdir()
    file = directory / "example.txt"
    file.write_text("first", encoding="utf-8")
    with workspace_scope(directory):
        first = {"old_string": "first", "new_string": "second"}
        second = {"old_string": "second", "new_string": "third"}
        result = edit_file("example.txt", edits=[first, {"old_string": "missing", "new_string": "lost"}])
        assert result.startswith("错误") and file.read_bytes() == b"first"
        assert edit_file("example.txt", edits=[first, second]).startswith("已编辑")
        assert file.read_bytes() == b"third"
        update={"old_string":"third","new_string":"fourth"}
        final={"old_string":"fourth","new_string":"done"}
        assert edit_file("example.txt",**update,edits=[update,final]).startswith("已编辑")
        assert file.read_bytes() == b"done"
        assert edit_file("example.txt",old_string="done",new_string="first",edits=[first,second]).startswith("已编辑")
        assert file.read_bytes() == b"third"
        assert edit_file("example.txt",**update,edits=[first]).startswith("错误")
        assert file.read_bytes() == b"third"


def test_external_tools_bridge() -> None:
    """装配层注入的外部工具：spec 进 tools 列表，调用走 raw caller。"""
    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["echo", "report"]
    raw["workers"]["root"]["can_spawn"] = []
    raw["workers"]["root"]["hooks"] = {}
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent, known_tools={"echo"})

    external = {
        "echo": (
            {
                "type": "function",
                "function": {
                    "name": "echo",
                    "description": "回显",
                    "parameters": {"type": "object",
                                   "properties": {"text": {"type": "string"}}},
                },
            },
            # A browser can return a UTF-16 slice ending midway through an emoji.
            lambda raw_args: f"echo:{raw_args} 中文🌈 \ud83c\udf08 \ud83c / \udf08",
        )
    }
    responder = TemplateResponder(
        {
            "root": [
                tool_chunks([("echo", {"text": "hi"})]),
                tool_chunks([("report", {"summary": "外部工具已调用", "verdict": "PASS"})]),
            ]
        }
    )
    provider = FakeProvider(responder)
    runtime = Runtime(workflow, provider, tmpdir(), external_tools=external)
    try:
        runtime.start("用外部工具")
        expected = 'echo:{"text": "hi"} 中文🌈 🌈 � / �'
        results = runtime.log.query(type="tool_result")
        assert results and results[0]["result"] == expected, results
        assert any(m.get("role") == "tool" and m.get("content") == expected for m in provider.seen[1])
    finally:
        runtime.log.close()


def test_registry_bridge_read() -> None:
    """真实能力工具（registry 里的 read）经 tool_bridge 接进运行时。"""
    from forchat import tools  # noqa: F401  触发工具注册
    from forchat.tool_bridge import build, known_names

    target = tmpdir() / "note.txt"
    target.write_text("hello from disk\n", encoding="utf-8")

    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["read", "report"]
    raw["workers"]["root"]["can_spawn"] = []
    raw["workers"]["root"]["hooks"] = {}
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent, known_tools=known_names())

    responder = TemplateResponder(
        {
            "root": [
                tool_chunks([("read", {"path": str(target)})]),
                tool_chunks([("report", {"summary": "读到了", "verdict": "PASS"})]),
            ]
        }
    )
    runtime = Runtime(workflow, FakeProvider(responder), tmpdir(), external_tools=build())
    runtime.start("读文件")
    results = runtime.log.query(type="tool_result")
    assert any("hello from disk" in event["result"] for event in results), results

def test_write_file_tool() -> None:
    from forchat import registry, tools  # noqa: F401  触发注册

    target = tmpdir() / "deep" / "note.txt"
    result = registry.execute("write_file", json.dumps({"path": str(target), "content": "内容"}))
    assert "已写入" in result, result
    assert target.read_text(encoding="utf-8") == "内容"


def test_git_tool_whitelist() -> None:
    from forchat import registry, tools  # noqa: F401

    denied = registry.execute("git", json.dumps({"args": "rm -rf ."}))
    assert "不在白名单" in denied, denied

    merged = registry.execute("git", json.dumps({"args": "merge"}))
    assert "不在白名单" not in merged, merged

    status = registry.execute("git", json.dumps({"args": "status --short"}))
    assert "不在白名单" not in status, status


def test_retry_provider_retries_before_first_chunk() -> None:
    from forchat.providers.retry import RetryProvider

    calls = {"n": 0}

    class Flaky:
        name = "flaky"

        def stream(self, model, messages, tools=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("模拟瞬时超时")
            yield {"choices": [{"delta": {"content": "ok"}}]}

    provider = RetryProvider(Flaky(), attempts=2, backoff=0, transient=(TimeoutError,))
    chunks = list(provider.stream("m", [], None))
    assert calls["n"] == 2
    assert chunks and chunks[0]["choices"][0]["delta"]["content"] == "ok"


def test_retry_provider_does_not_retry_midstream() -> None:
    """已经吐出分片后再失败不能重试，否则内容会重复。"""
    from forchat.providers.retry import RetryProvider

    calls = {"n": 0}

    class MidFail:
        name = "mid"

        def stream(self, model, messages, tools=None):
            calls["n"] += 1
            yield {"choices": [{"delta": {"content": "half"}}]}
            raise TimeoutError("流到一半断了")

    provider = RetryProvider(MidFail(), attempts=3, backoff=0, transient=(TimeoutError,))
    got = []
    try:
        for chunk in provider.stream("m", [], None):
            got.append(chunk)
    except TimeoutError:
        pass
    else:
        raise AssertionError("应当把异常抛出来")

    assert len(got) == 1
    assert calls["n"] == 1


def test_retry_provider_exhausts_attempts() -> None:
    from forchat.providers.retry import RetryProvider

    calls = {"n": 0}

    class AlwaysDown:
        name = "down"

        def stream(self, model, messages, tools=None):
            calls["n"] += 1
            raise ConnectionError("连不上")
            yield  # pragma: no cover

    provider = RetryProvider(AlwaysDown(), attempts=3, backoff=0, transient=(ConnectionError,))
    try:
        list(provider.stream("m", [], None))
    except ConnectionError:
        pass
    else:
        raise AssertionError("重试耗尽后应当抛出原异常")
    assert calls["n"] == 3


def test_pricing_math_and_unknown() -> None:
    from forchat.pricing import Price, Pricing

    pricing = Pricing({"m": Price(input_per_m=1.0, output_per_m=2.0)})
    assert pricing.cost("m", 1_000_000, 0) == 1.0
    assert pricing.cost("m", 0, 1_000_000) == 2.0
    assert pricing.cost("m", 1_000_000, 1_000_000) == 3.0
    assert pricing.cost("unknown-model", 10, 10) is None


def test_pricing_uses_cache_hit_and_peak_hours() -> None:
    from datetime import datetime, timedelta, timezone

    from forchat.pricing import Price, Pricing

    pricing = Pricing({"m": Price(
        input_per_m=2.0, output_per_m=8.0,
        cache_hit_per_m=0.04, cache_miss_per_m=2.0,
        currency="CNY", offpeak_multiplier=0.5,
    )})
    tz = timezone(timedelta(hours=8))
    peak = datetime(2026, 11, 6, 10, 0, tzinfo=tz).timestamp()
    offpeak = datetime(2026, 11, 7, 10, 0, tzinfo=tz).timestamp()
    # 1M 命中 + 1M 未命中 + 1M 输出：0.04 + 2 + 8
    assert pricing.cost("m", 2_000_000, 1_000_000, 1_000_000, 1_000_000, at=peak) == 10.04
    assert pricing.cost("m", 2_000_000, 1_000_000, 1_000_000, 1_000_000, at=offpeak) == 5.02
    assert pricing.currency("m") == "CNY"


def test_runtime_report_includes_cost() -> None:
    from forchat.pricing import Price, Pricing

    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["report"]
    raw["workers"]["root"]["can_spawn"] = []
    raw["workers"]["root"]["hooks"] = {}
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)

    responder = TemplateResponder({"root": [tool_chunks([("report", {"summary": "ok", "verdict": "PASS"})])]})
    runtime = Runtime(
        workflow,
        FakeProvider(responder),
        tmpdir(),
        pricing=Pricing({"fake": Price(input_per_m=1.0, output_per_m=2.0)}),
    )
    root = runtime.start("任务")

    assert root.report.cost_usd is not None
    assert root.report.cost_usd > 0
    finished = runtime.log.query(type="run_finished")[-1]
    assert finished["total_cost_usd"] > 0


def test_budget_cost_is_soft() -> None:
    """成本预算同样是记账：超了继续跑，留 budget_exceeded 事件。"""
    from forchat.pricing import Price, Pricing

    raw = json.loads(MINIMAL.read_text(encoding="utf-8"))
    raw["workers"]["root"]["tools"] = ["read_state", "report"]
    raw["workers"]["root"]["can_spawn"] = []
    raw["workers"]["root"]["hooks"] = {}
    raw["workers"]["root"]["budget"] = {
        "tokens": 20000, "wall_seconds": 600, "max_cost_usd": 0.00001,
    }
    workflow = WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)

    responder = TemplateResponder(
        {
            "root": [
                tool_chunks([("read_state", {})]),
                tool_chunks([("report", {"summary": "成本超了也完成", "verdict": "PASS"})]),
            ]
        }
    )
    runtime = Runtime(
        workflow,
        FakeProvider(responder),
        tmpdir(),
        pricing=Pricing({"fake": Price(input_per_m=1.0, output_per_m=100.0)}),
    )
    root = runtime.start("任务")

    assert runtime.log.query(type="budget_exceeded"), "超预算应当留事件"
    assert root.status == "done"
    assert root.report.summary == "成本超了也完成"




def test_read_supports_offset_and_limit() -> None:
    import os

    from forchat import registry, tools  # noqa: F401

    work = tmpdir()
    (work / "big.txt").write_text(
        "\n".join(f"line {i}" for i in range(1, 501)), encoding="utf-8"
    )
    old = os.getcwd()
    os.chdir(work)
    try:
        out = registry.execute(
            "read", json.dumps({"path": "big.txt", "offset": 400, "limit": 5})
        )
    finally:
        os.chdir(old)
    assert " 400 | line 400" in out, out
    assert "line 404" in out and "line 405" not in out
    assert "共 500 行" in out


def test_read_json_exposes_newlines_and_reports_partial_reads() -> None:
    """The integrator must be able to verify terminal newlines through the tool."""
    from forchat import registry
    from forchat.isolation import workspace_scope
    from forchat.tools.read import read  # noqa: F401 - register the actual tool

    root = tmpdir()
    (root / "source.txt").write_bytes(b"first\r\nsecond\nlast")
    (root / "empty.txt").touch()
    with workspace_scope(root):
        def result(path, **args):
            return json.loads(registry.execute("read", json.dumps({"path": path, "format": "json", **args})))

        whole = result("source.txt")
        assert whole == {"text": "first\nsecond\nlast", "complete": True}
        assert result("source.txt", offset=2, limit=1) == {"text": "second\n", "complete": False}
        assert result("empty.txt") == {"text": "", "complete": True}
        (root / "long.txt").write_text("x" * 12001, encoding="utf-8")
        error = registry.execute("read", '{"path":"long.txt","format":"json"}')
        assert "错误" in error and "limit" in error


def test_read_directory_is_actionable() -> None:
    """Windows 下 open(dir) 是 PermissionError，必须提示用 glob，而不是让模型重试。"""
    from forchat import registry, tools  # noqa: F401

    out = registry.execute("read", json.dumps({"path": "."}))
    assert "是目录" in out and "glob" in out, out


def test_edit_file_unique_and_replace_all() -> None:
    import os

    from forchat import registry, tools  # noqa: F401

    work = tmpdir()
    (work / "a.txt").write_text("alpha\nbeta\nalpha\n", encoding="utf-8")
    old = os.getcwd()
    os.chdir(work)
    try:
        ambiguous = registry.execute(
            "edit_file", json.dumps({"path": "a.txt", "old_string": "alpha", "new_string": "x"})
        )
        assert "出现" in ambiguous and "replace_all" in ambiguous, ambiguous
        assert "1, 3" in ambiguous and (work / "a.txt").read_text() == "alpha\nbeta\nalpha\n"

        every = registry.execute(
            "edit_file",
            json.dumps({"path": "a.txt", "old_string": "alpha", "new_string": "X", "replace_all": True}),
        )
        assert "已编辑" in every, every

        single = registry.execute(
            "edit_file",
            json.dumps({"path": "a.txt", "old_string": "beta", "new_string": "BETA"}),
        )
        assert "已编辑" in single, single
    finally:
        os.chdir(old)
    assert (work / "a.txt").read_text(encoding="utf-8") == "X\nBETA\nX\n"


def test_grep_and_glob() -> None:
    import os

    from forchat import registry, tools  # noqa: F401

    work = tmpdir()
    (work / "a.py").write_text("x = 1  # TODO fix\n", encoding="utf-8")
    (work / "b.md").write_text("TODO docs\n", encoding="utf-8")
    (work / "sub").mkdir()
    (work / "sub" / "c.py").write_text("print('ok')\n", encoding="utf-8")

    old = os.getcwd()
    os.chdir(work)
    try:
        hit = registry.execute("grep", json.dumps({"pattern": "TODO", "include": "*.py"}))
        listing = registry.execute("glob", json.dumps({"pattern": "**/*.py"}))
    finally:
        os.chdir(old)

    assert "a.py:1" in hit, hit
    assert "b.md" not in hit, hit
    assert "a.py" in listing and "c.py" in listing, listing
    assert "b.md" not in listing, listing


def test_web_fetch_blocks_private_by_default() -> None:
    from forchat import registry, tools  # noqa: F401

    out = registry.execute("web_fetch", json.dumps({"url": "http://127.0.0.1:1/x"}))
    assert "拒绝访问内网" in out, out


def test_web_fetch_reads_local_page_when_allowed() -> None:
    import http.server
    import os
    import threading

    from forchat import registry, tools  # noqa: F401

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"<html><body><h1>hello</h1><script>x</script>world</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old = os.environ.get("FORCHAT_WEB_ALLOW_PRIVATE")
    os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = "1"
    try:
        out = registry.execute(
            "web_fetch",
            json.dumps({"url": f"http://127.0.0.1:{server.server_address[1]}/"}),
        )
    finally:
        server.shutdown()
        server.server_close()
        if old is None:
            os.environ.pop("FORCHAT_WEB_ALLOW_PRIVATE", None)
        else:
            os.environ["FORCHAT_WEB_ALLOW_PRIVATE"] = old

    assert "hello" in out and "world" in out, out
    assert "<h1>" not in out, out


def test_list_parameter_schema() -> None:
    """list[dict] 必须生成 array schema，不能退化成 string。"""
    from forchat import registry, tools  # noqa: F401

    params = registry.REGISTRY["run_checks"].parameters
    assert params["properties"]["checks"]["type"] == "array", params
    assert params["properties"]["checks"]["items"]["type"] == "object", params
    assert "trusted_root" not in params["properties"], params


def test_union_parameter_schema() -> None:
    """list[str] | str 不能丢掉 string 分支，否则 shell 模式 schema 错误。"""
    from forchat import registry, tools  # noqa: F401

    command = registry.REGISTRY["bash"].parameters["properties"]["command"]
    assert "anyOf" in command, command
    assert {"type": "array", "items": {"type": "string"}} in command["anyOf"]
    assert {"type": "string"} in command["anyOf"]


def main() -> int:
    checks = [
        ("外部工具 schema 桥接", test_external_tools_bridge),
        ("registry 桥接 read", test_registry_bridge_read),
        ("write_file", test_write_file_tool),
        ("git 白名单", test_git_tool_whitelist),
        ("RetryProvider：首片前重试", test_retry_provider_retries_before_first_chunk),
        ("RetryProvider：流中不重试", test_retry_provider_does_not_retry_midstream),
        ("RetryProvider：重试耗尽", test_retry_provider_exhausts_attempts),
        ("价目表换算", test_pricing_math_and_unknown),
        ("运行时报告含成本", test_runtime_report_includes_cost),
        ("成本预算只记账", test_budget_cost_is_soft),
        ("read offset/limit", test_read_supports_offset_and_limit),
        ("edit_file 唯一/全替换", test_edit_file_unique_and_replace_all),
        ("grep 与 glob", test_grep_and_glob),
        ("web_fetch 拒绝内网", test_web_fetch_blocks_private_by_default),
        ("web_fetch 抓页面", test_web_fetch_reads_local_page_when_allowed),
        ("list 参数 schema", test_list_parameter_schema),
        ("union 参数 schema", test_union_parameter_schema),
    ]
    return run("工具自检", checks)


if __name__ == "__main__":
    raise SystemExit(main())
