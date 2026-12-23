"""Exercise the project model stream's process boundary without a model account."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from forchat import exec as process_exec
from forchat.stream_exec import ProcessStreamFactory, StreamKilled


def stream_probe(tmp_path, monkeypatch, child_code, idle_timeout):
    helper = tmp_path / "stream_probe.py"
    helper.write_text(
        "import json, sys, time\n"
        "request = json.loads(sys.stdin.readline())\n"
        "def emit(data): print(json.dumps(data), flush=True)\n"
        "def chunk(text): emit({'chunk': {'choices': [{'delta': {'content': text}}]}})\n"
        + textwrap.dedent(child_code),
        encoding="utf-8",
    )
    children = []
    spawn = process_exec.spawn

    def launch_probe(argv, **kwargs):
        child = spawn([sys.executable, "-u", str(helper), str(len(children) + 1)], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(process_exec, "spawn", launch_probe)
    return ProcessStreamFactory("test", chunk_timeout=idle_timeout, attempts=2), children


@pytest.mark.parametrize("initial_response", [
    "emit({'error': 'transient', 'retryable': True})",
    "time.sleep(15)",
    "sys.exit(0)",
    "sys.exit(7)",
], ids=["transport-error", "idle-before-first-frame", "eof-with-zero-exit", "eof-with-nonzero-exit"])
def test_preoutput_retry_recovers_and_reaps_both_attempts(tmp_path, monkeypatch, initial_response):
    factory, children = stream_probe(tmp_path, monkeypatch, f"""
        if sys.argv[1] == "1":
            {initial_response}
        else:
            chunk("completed")
            emit({{'done': True}})
    """, idle_timeout=1.2)
    assert [item["choices"][0]["delta"]["content"] for item in factory([], [])] == ["completed"]
    assert len(children) == 2 and all(child.poll() is not None for child in children)


def test_nonretryable_provider_error_is_not_reconnected(tmp_path, monkeypatch):
    factory, children = stream_probe(tmp_path, monkeypatch, """
        emit({'error': 'invalid request', 'retryable': False})
        sys.exit(1)
    """, idle_timeout=1.5)
    with pytest.raises(StreamKilled, match="invalid request"):
        list(factory([], []))
    assert len(children) == 1 and children[0].poll() == 1


@pytest.mark.parametrize("exit_code", [0, 7])
def test_partial_output_without_done_is_a_failed_stream(tmp_path, monkeypatch, exit_code):
    factory, children = stream_probe(tmp_path, monkeypatch, f"""
        chunk("partial")
        sys.exit({exit_code})
    """, idle_timeout=1.5)
    stream = factory([], [])
    assert next(stream)["choices"][0]["delta"]["content"] == "partial"
    with pytest.raises(StreamKilled) as caught:
        next(stream)
    assert "timeout" not in str(caught.value).lower()
    assert len(children) == 1 and children[0].poll() == exit_code


def test_active_stream_may_outlive_idle_limit(tmp_path, monkeypatch):
    factory, children = stream_probe(tmp_path, monkeypatch, """
        for i in range(8):
            emit({'chunk': {'choices': [{'delta': {'reasoning_content': str(i)}}]}})
            time.sleep(0.2)
        emit({'chunk': {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '{}'}}]}}]}})
        emit({'chunk': {'choices': [], 'usage': {'prompt_tokens': 9, 'completion_tokens': 7}}})
        emit({'done': True})
    """, idle_timeout=1.2)
    result = list(factory([], []))
    assert [item["choices"][0]["delta"]["reasoning_content"] for item in result[:-2]] == [str(i) for i in range(8)]
    assert result[-2]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] == "{}"
    assert result[-1]["usage"] == {"prompt_tokens": 9, "completion_tokens": 7}
    assert len(children) == 1 and children[0].poll() is not None


def test_noise_does_not_prolong_a_stalled_stream(tmp_path, monkeypatch):
    factory, children = stream_probe(tmp_path, monkeypatch, """
        chunk("partial")
        for i in range(20):
            print("invalid protocol line", flush=True)
            emit({'diagnostic': 'still connected'})
            time.sleep(0.1)
        emit({'done': True})
    """, idle_timeout=1.2)
    stream = factory([], [])
    assert next(stream)["choices"][0]["delta"]["content"] == "partial"
    with pytest.raises(StreamKilled):
        next(stream)
    assert len(children) == 1 and children[0].poll() is not None


def test_cancel_reaps_inflight_stream_without_resubmission(tmp_path, monkeypatch):
    factory, children = stream_probe(tmp_path, monkeypatch, """
        chunk("in flight")
        time.sleep(15)
        chunk("late")
        emit({'done': True})
    """, idle_timeout=10)
    cancel = threading.Event()
    stream = factory([], [], cancel)
    assert next(stream)["choices"][0]["delta"]["content"] == "in flight"
    cancel.set()
    with pytest.raises(StreamKilled, match="cancel"):
        next(stream)
    assert len(children) == 1 and children[0].poll() is not None


def test_reader_start_failure_reaps_its_process(tmp_path, monkeypatch):
    factory, children = stream_probe(tmp_path, monkeypatch, "time.sleep(15)", idle_timeout=2)

    def refuse_start(thread):
        raise RuntimeError("test reader start refused")

    monkeypatch.setattr(threading.Thread, "start", refuse_start)
    try:
        with pytest.raises(RuntimeError, match="reader start refused"):
            list(factory([], []))
        assert len(children) == 1 and children[0].poll() is not None
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


def test_abrupt_host_exit_releases_its_inflight_model_child(tmp_path):
    # The test host exposes only its child's PID after receiving the first frame.
    script = tmp_path / "feed.json"
    script.write_text(json.dumps([{"choices": [{"delta": {"content": "ready"}}]}, {"sleep": 20}]), encoding="utf-8")
    ready = tmp_path / "ready"
    host_code = textwrap.dedent("""
        import sys
        from pathlib import Path
        from forchat import exec as process_exec
        from forchat.stream_exec import ProcessStreamFactory
        captured = []
        spawn = process_exec.spawn
        def remember(*args, **kwargs):
            process = spawn(*args, **kwargs)
            captured.append(process.pid)
            return process
        process_exec.spawn = remember
        stream = ProcessStreamFactory('fixture', chunk_timeout=30)([], [])
        assert next(stream)['choices'][0]['delta']['content'] == 'ready'
        Path(sys.argv[1]).write_text(str(captured[0]), encoding='ascii')
        list(stream)
    """)
    env = dict(os.environ, FORCHAT_STREAM_CHILD_SCRIPT=str(script))
    host = subprocess.Popen([sys.executable, "-c", host_code, str(ready)], env=env,
                            cwd=Path(__file__).resolve().parents[1], start_new_session=os.name != "nt",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    handle = None
    child_pid = None
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if ready.exists() and ready.read_text(encoding="ascii"):
                break
            assert host.poll() is None, "test host stopped before the first model frame"
            time.sleep(0.025)
        child_pid = int(ready.read_text(encoding="ascii"))
        if os.name == "nt":
            import _winapi
            handle = _winapi.OpenProcess(0x00100001, False, child_pid)  # SYNCHRONIZE | TERMINATE
        host.kill()
        host.wait(timeout=5)
        if handle is not None:
            assert _winapi.WaitForSingleObject(handle, 3000) == _winapi.WAIT_OBJECT_0
        else:
            from forchat.trigger_store import _process_exists
            deadline = time.monotonic() + 3
            while _process_exists(child_pid):
                # A container init can delay reaping an already terminated orphan.
                stat = Path(f"/proc/{child_pid}/stat")
                try:
                    if stat.read_text().rpartition(") ")[2].startswith("Z "):
                        break
                except FileNotFoundError:
                    pass
                assert time.monotonic() < deadline, "model child survived the test host"
                time.sleep(0.025)
    finally:
        if host.poll() is None:
            host.kill()
        host.wait(timeout=5)
        if handle is not None:
            if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0:
                _winapi.TerminateProcess(handle, 1)
            _winapi.CloseHandle(handle)
        elif child_pid is not None and os.name != "nt":
            try:
                if os.getpgid(child_pid) == host.pid:
                    os.killpg(host.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
