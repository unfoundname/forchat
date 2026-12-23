"""Desktop project runs use cancellable model streams; injected providers and chats keep their own stream."""
import json
import time
from pathlib import Path

from forchat.primitives import EventLog
from forchat.providers import FakeProvider, tool_chunks
from forchat.server import _default_manager
from forchat.server_manager import RunManager


def _package(root):
    directory = root / "examples" / "workflows" / "sample"
    directory.mkdir(parents=True)
    path = directory / "workflow.json"
    path.write_text(json.dumps({
        "name": "sample", "entry": "root", "workers": {"root": {"role": "Report.", "tools": ["report"]}},
    }), encoding="utf-8")
    return path


def _report(summary):
    return tool_chunks([("report", {"verdict": "PASS", "summary": summary})])


def _ended(manager, started, deliveries=1):
    directory = Path(started["run_dir"])
    until = time.monotonic() + 15
    while time.monotonic() < until:
        events = list(EventLog.iter_existing(directory))
        if sum(event["type"] == "run_finished" for event in events) == deliveries and started["id"] not in manager._running:
            return events
        time.sleep(.02)
    raise AssertionError(f"run {started['id']} did not finish")


def test_desktop_project_run_uses_child_and_selected_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("FORCHAT_API_KEY", raising=False)
    monkeypatch.setenv("FORCHAT_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("FORCHAT_MODEL", "project-model")
    package = _package(tmp_path)
    monkeypatch.setattr("forchat.workflow_registry.BUILTIN_WORKFLOWS", package.parent.parent)
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(tmp_path / "profile"))
    script = tmp_path / "chunks.json"
    script.write_text(json.dumps(_report("from child")), encoding="utf-8")
    monkeypatch.setenv("FORCHAT_STREAM_CHILD_SCRIPT", str(script))
    manager = _default_manager()
    started = manager.start("sample", "exercise the project entry point")
    events = _ended(manager, started)
    assert [e["report"]["summary"] for e in events if e["type"] == "report"] == ["from child"]
    assert {e["model"] for e in events if e["type"] == "worker_usage"} == {"project-model"}
    monkeypatch.setenv("FORCHAT_MODEL", "updated-model")
    script.write_text(json.dumps(_report("second delivery")), encoding="utf-8")
    assert manager.resume(started["id"], text="make one more delivery")
    later = _ended(manager, started, deliveries=2)
    assert [e["report"]["summary"] for e in later if e["type"] == "report"] == ["from child", "second delivery"]
    assert [e["model"] for e in later if e["type"] == "worker_usage"] == ["project-model", "updated-model"]


def test_injected_provider_and_direct_chat_keep_original_stream(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    package = _package(tmp_path)
    manager = RunManager(tmp_path / ".runs", package.parent.parent,
                         lambda: FakeProvider(lambda messages: _report("injected")))
    started = manager.start("sample", "custom provider")
    assert [e["report"]["summary"] for e in _ended(manager, started) if e["type"] == "report"] == ["injected"]

    def project_only(_model):
        raise AssertionError("ordinary chat attempted to use a project stream")

    manager.project_stream_factory = project_only
    seed = tmp_path / "seed"
    seed.mkdir()
    interaction = manager.start_interaction(
        package, tmp_path / "replies", [{"role": "user", "content": "hi"}], seed=seed,
        model="discussion-model",
    )
    events = _ended(manager, interaction)
    assert [e["report"]["summary"] for e in events if e["type"] == "report"] == ["injected"]
    assert {e["model"] for e in events if e["type"] == "worker_usage"} == {"discussion-model"}
