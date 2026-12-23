"""run_shell：显式 shell 能力、cwd 限制。"""
from __future__ import annotations

import json
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run

from forchat import registry  # noqa: F401
from forchat.workflows.definition import WorkerTemplate
from forchat.workflows.runtime_tool_specs import ToolSpecsMixin


def test_agent_sees_one_execution_tool() -> None:
    from forchat.tool_bridge import build, known_names

    for names in (registry.REGISTRY, build(), known_names()):
        assert set(names) & {"bash", "run_shell", "run_command"} == {"bash"}
    out = registry.execute("bash", json.dumps({
        "command": ["python", "-c", "print(1)"], "shell": True,
    }))
    assert "必须是字符串" in out, out
    class Dummy(ToolSpecsMixin):
        external = build()

    tpl = WorkerTemplate(name="runner", role="run", tools=["run_shell", "run_command"])
    names = [spec["function"]["name"] for spec in Dummy()._tool_specs(tpl)]
    assert names.count("bash") == 1
    assert not {"run_command", "run_shell"} & set(names)


def test_legacy_workflow_migrates_terminal_names_and_preserves_command_boundaries(tmp_path):
    from forchat.primitives import WorkflowDef
    from forchat.tool_bridge import known_names

    raw = {"name":"legacy", "entry":"root", "shared_tools":["run_shell"],
           "workers":{"root":{"role":"Run run_command then report.", "tools":["run_command","report"],
                              "command_scope":[["python","check.py"]]}}}
    flow = WorkflowDef.from_dict(raw, tmp_path, known_tools=known_names())
    worker = flow.workers["root"]
    assert worker.tools.count("bash") == 1 and set(worker.tools) == {"bash", "report"}
    assert worker.command_scope[0].argv == ("python","check.py")
    assert "run_command" not in worker.role
    assert set(flow.shared_tools) == {"bash"}
    assert "run_command" not in json.dumps(flow.to_dict()) and "run_shell" not in json.dumps(flow.to_dict())


def test_saved_worker_catalog_exposes_only_one_terminal_without_editing_the_source(tmp_path):
    from forchat.primitives.worker_catalog import load_worker_catalog

    folder = tmp_path / "legacy"
    folder.mkdir()
    source = json.dumps({"tools": ["run_shell", "read", "run_command"]})
    (folder / "worker.json").write_text(source, encoding="utf8")
    (folder / "role.md").write_text("用run_command自测。参考 tools/run_command.py。", encoding="utf8")
    entry = load_worker_catalog(tmp_path).get("legacy")
    assert entry["tools"] == ["bash", "read"]
    assert entry["role"] == "用bash自测。参考 tools/run_command.py。"
    assert (folder / "worker.json").read_text(encoding="utf8") == source


def test_recovery_and_usage_cannot_repeat_or_hide_a_legacy_terminal_call(tmp_path):
    from types import SimpleNamespace

    from forchat.evaluation_evidence import delivery_checks
    from forchat.primitives import EventLog
    from forchat.primitives.runtime_launch import FirstTurnRecovery

    log = EventLog(tmp_path)
    command = {"command": ["python", "publish.py"]}
    try:
        log.append("tool_call", worker_id="w", tool="run_command", arguments=command)
        log.append("tool_result", worker_id="w", tool="run_command", result="already ran")
        recovery = FirstTurnRecovery("w", False)
        recovery.load_history(SimpleNamespace(_spawn_keys={}, log=log), {})
        answer = recovery.tool_result({"name": "bash", "arguments": json.dumps(command)})
        assert answer and "already ran" in answer
        log.append("tool_call", worker_id="w", tool="bash", arguments=command)
        for limits in ({"bash": 1}, {"run_command": 1, "run_shell": 0}):
            rows = delivery_checks({"tool_call_limits": limits}, None, list(log.iter_events("tools")), "w")
            assert rows == [{"name": "tool_calls.bash", "observed": 2, "limit": 1, "status": "fail"}]
        assert next(log.iter_events("tools"))["tool"] == "run_command"
    finally:
        log.close()


def test_resume_presents_the_current_name_and_keeps_saved_history_verbatim(tmp_path):
    from forchat.primitives import Runtime, WorkflowDef
    from forchat.providers import FakeProvider, tool_chunks
    from forchat.tool_bridge import build

    tools = build()
    flow = WorkflowDef.from_dict({
        "name": "restore", "entry": "dev",
        "workers": {"dev": {"role": "Use bash.", "tools": ["bash", "report"], "max_rounds": 1}},
    }, tmp_path, known_tools=set(tools))
    first = Runtime(flow, FakeProvider([tool_chunks([("bash", {"command": ["python", "--version"]})])]),
                    tmp_path / "run", external_tools=tools)
    try:
        owner = first.start("Retain the literal user text run_command.")
    finally:
        first.log.close()
    snapshot = tmp_path / "run/workers" / (owner.id + ".jsonl")
    # A legacy transcript predates persistent tool definitions.
    records = [json.loads(line) for line in snapshot.read_text(encoding="utf8").splitlines()]
    for record in records:
        record.pop("published_tools", None)
    prior = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).replace("bash", "run_command").encode("utf8")
    snapshot.write_bytes(prior)
    observed = []

    def respond(messages):
        observed.extend(messages)
        return tool_chunks([("report", {"verdict": "PASS", "summary": "done"})])

    resumed = Runtime(flow, FakeProvider(respond), tmp_path / "run", external_tools=tools)
    try:
        assert resumed.resume_worker(owner.id).status == "done"
        assert "Use run_command." in observed[0]["content"]
        assert any(m["role"] == "user" and "仅使用 bash" in m["content"] for m in observed[1:])
        assert "literal user text run_command" in observed[1]["content"]
        assert [c["function"]["name"] for m in observed for c in m.get("tool_calls", [])] == ["bash"]
        tools = resumed.load_worker_state(owner.id)["published_tools"]
        names = [spec["function"]["name"] for spec in tools]
        assert names.count("bash") == 1 and not {"run_command", "run_shell"}.intersection(names)
        assert snapshot.read_bytes().startswith(prior)
    finally:
        resumed.log.close()


def test_run_shell_and_cwd() -> None:
    ok = registry.execute("bash", json.dumps({
        "command": "echo shell-ok", "shell": True,
    }))
    assert "exit=0" in ok and "shell-ok" in ok, ok

    outside = registry.execute("bash", json.dumps({
        "command": "echo hi", "cwd": "../", "shell": True}))
    assert "cwd 越界" in outside, outside


def test_run_shell_timeout_kills_child_server() -> None:
    """Windows：超时必须杀整棵进程树，否则 http.server 占住管道永久卡住。"""
    if sys.platform != "win32":
        return
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    started = time.time()
    out = registry.execute("bash", json.dumps({
        "command": f"python -m http.server {port}",
        "shell": True,
        "timeout_seconds": 1,
    }))
    assert "超时" in out, out
    assert time.time() - started < 8, out
    with socket.socket() as probe:
        probe.settimeout(0.5)
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def main() -> int:
    return run("bash 自检", [
        ("执行 / cwd", test_run_shell_and_cwd),
        ("超时杀进程树", test_run_shell_timeout_kills_child_server),
        ("模型只看到一个执行工具", test_agent_sees_one_execution_tool),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
