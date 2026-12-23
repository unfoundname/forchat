"""Run the desktop bridge with filesystem-backed leases and fake guest callbacks."""
import hashlib
import json
from pathlib import PureWindowsPath
from threading import Event, Thread
from time import time
from uuid import uuid4

import pytest
from test_installed_guest import _record, guest

from forchat import installed_desktop
from forchat.installed_desktop import DesktopSandboxBroker, run_desktop_once
from forchat.remote_queue import RemoteQueue
from forchat.subproc import SandboxUnavailable


def _offline_guest(request_path, output, *, okay=True):
    request = json.loads(request_path.read_bytes())
    manifest, plan = request["manifest"], request["plan"]
    output.mkdir()
    (output / "artifacts").mkdir()

    def capture(_, image):
        name = hashlib.sha256(image).hexdigest() + ".png"
        path = output / "artifacts" / name
        path.write_bytes(image)
        return path.relative_to(output).as_posix()

    result = _record(PureWindowsPath(r"C:\Offline\execution"), request["exe"],
                     request["database"], manifest, plan, capture, okay=okay)
    (output / "measurement.json").write_text(json.dumps({"identity": request["identity"], "measurement": result}),
                                              encoding="utf8")
    (output / "unused.exe").write_bytes(b"unsolicited output")
    return "exact-fixture-desktop-guest"


@pytest.fixture
def spool(tmp_path):
    root = tmp_path / "private-desktop-spool"
    root.mkdir()
    return root


@pytest.mark.parametrize("okay", [True, False])
def test_broker_uses_same_request_and_approved_result_only(spool, guest, okay):
    request, request_path, installer, output = guest
    seen = []
    (request_path.parent / "outside-request.txt").write_bytes(b"must not be transferred")

    def ready():
        seen.append("ready")

    def launch(staged, target):
        seen.append("launch")
        assert staged.is_relative_to(spool) and staged != request_path
        assert {path.name for path in staged.parent.iterdir()} == {"request.json", installer.name}
        assert json.loads(staged.read_bytes()) == request
        assert (staged.parent / installer.name).read_bytes() == installer.read_bytes()
        return _offline_guest(staged, target, okay=okay)

    broker = DesktopSandboxBroker(spool, lambda: run_desktop_once(spool, launch=launch, ready=ready), timeout=5)
    assert broker.ready() is None
    assert broker.launch(request_path, output) == "exact-fixture-desktop-guest"
    assert seen == ["ready", "launch"]
    assert {path.name for path in output.iterdir()} == {"measurement.json", "artifacts"}
    assert json.loads((output / "measurement.json").read_bytes())["measurement"]["ok"] is okay
    assert len(list((output / "artifacts").iterdir())) == 1
    assert not list((spool / "work").glob(f"*/input/{installer.name}"))
    assert len(list((spool / "work").glob("*/result/measurement.json"))) == 1


def test_expired_or_cancelled_pending_task_is_not_run(spool):
    queue = RemoteQueue(spool)
    expired, cancelled = uuid4().hex, uuid4().hex
    assert queue.submit(expired, {"kind": "ready", "deadline": time() - 1})
    assert queue.submit(cancelled, {"kind": "ready", "deadline": time() + 100})
    queue.cancel(cancelled)
    no_callback = lambda *_: pytest.fail("expired request reached a desktop callback")
    assert run_desktop_once(spool, launch=no_callback, ready=no_callback) is False
    assert queue.result(expired)["error"] == queue.result(cancelled)["error"] == "请求取消或已过期"
    assert not list((spool / "leases").glob("*.json"))


def test_active_or_unrelated_pending_work_is_preserved(spool):
    queue = RemoteQueue(spool)
    task = uuid4().hex
    assert queue.submit(task, {"kind": "ready", "deadline": time() + 100})
    no_start = lambda: pytest.fail("unrelated work must not be started by a new broker")
    broker = DesktopSandboxBroker(spool, no_start, timeout=5)
    with pytest.raises(SandboxUnavailable, match="等待领取"):
        broker.ready()
    assert queue.lease("prior-agent")[0] == task
    with pytest.raises(SandboxUnavailable, match="被执行者领取"):
        broker.ready()
    assert not queue.cancelled(task)
    with pytest.raises(SandboxUnavailable, match="尚未结清"):
        run_desktop_once(spool, launch=no_start, ready=no_start)


def test_timeout_cancels_pending_work_only(spool):
    broker = DesktopSandboxBroker(spool, lambda: None, timeout=.15)
    with pytest.raises(SandboxUnavailable, match="等待桌面验收超时"):
        broker.ready()
    task, = (spool / "tasks").glob("*.json")
    assert broker.queue.cancelled(task.stem)
    no_callback = lambda *_: pytest.fail("timed-out request reached a desktop callback")
    assert not run_desktop_once(spool, launch=no_callback, ready=no_callback)


def test_waiter_timeout_keeps_the_live_worker_and_its_result(spool, guest, monkeypatch):
    monkeypatch.setattr(installed_desktop, "_INSTALL_ERROR_RESPONSE_GRACE", .1)
    _, request_path, installer, output = guest
    active, finish = Event(), Event()

    def launch(staged, target):
        active.set()
        assert finish.wait(10)
        return _offline_guest(staged, target)

    worker = Thread(target=lambda: run_desktop_once(spool, launch=launch, ready=None), daemon=True)

    def start():
        worker.start()
        assert active.wait(3)

    broker = DesktopSandboxBroker(spool, start, timeout=.35)
    try:
        with pytest.raises(SandboxUnavailable, match="等待桌面验收超时"):
            broker.launch(request_path, output)
        lease, = (spool / "leases").glob("*.json")
        task_id = json.loads(lease.read_bytes())["task_id"]
        staged = spool / "work" / task_id / "input" / installer.name
        assert worker.is_alive() and not broker.queue.cancelled(task_id)
        assert staged.read_bytes() == installer.read_bytes()
        second = DesktopSandboxBroker(spool, lambda: pytest.fail("second worker must not start"), timeout=5)
        with pytest.raises(RuntimeError, match="already executing"):
            second.ready()
    finally:
        finish.set()
        worker.join(5)
    result = broker.queue.result(task_id)
    assert result["job_id"] == task_id and result["guest_id"] == "exact-fixture-desktop-guest"
    assert not staged.exists()
    assert (spool / "work" / task_id / "result" / "measurement.json").is_file()
    assert not output.exists()


@pytest.mark.parametrize("result_kind", ["error", "late-pass", "wrong-job", "other-agent"])
def test_broker_grace_surfaces_only_owned_errors_while_leaving_deadline_and_pass_binding(spool, guest, monkeypatch,
                                                                                       result_kind):
    _, request_path, _, output = guest
    queue = RemoteQueue(spool)
    clock = [0.]
    claim = []
    finished = []
    pending_agent = "another-agent" if result_kind == "other-agent" else installed_desktop._AGENT

    def start():
        claim.extend(queue.lease(pending_agent))

    def sleep(duration):
        clock[0] += duration
        if clock[0] < .24 or finished:
            return
        task_id, value, token = claim
        result = {"job_id": task_id, "kind": value["kind"]}
        if result_kind == "late-pass":
            result.update(guest_id="late-pass", measurement_sha256="a" * 64)
        else:
            result["error"] = "sandbox cleanup delivered diagnosis"
            if result_kind == "wrong-job":
                result["job_id"] = "f" * 32
        assert queue.complete(task_id, pending_agent, token, result)
        finished.append(clock[0])

    monkeypatch.setattr(installed_desktop, "monotonic", lambda: clock[0])
    monkeypatch.setattr(installed_desktop, "sleep", sleep)
    monkeypatch.setattr(installed_desktop, "_INSTALL_ERROR_RESPONSE_GRACE", .3)
    broker = DesktopSandboxBroker(spool, start, timeout=.2)
    message = {"error": "sandbox cleanup delivered diagnosis", "wrong-job": "回执与本次请求不一致"}.get(
        result_kind, "等待桌面验收超时",
    )
    with pytest.raises(SandboxUnavailable, match=message):
        broker.launch(request_path, output)
    assert not output.exists() and not queue.cancelled(claim[0])
    assert bool(finished) == (result_kind != "other-agent")


def test_changed_exe_in_spool_is_rejected_before_guest_launch(spool, guest):
    _, request_path, installer, output = guest

    def start():
        staged, = (spool / "work").glob(f"*/input/{installer.name}")
        staged.write_bytes(staged.read_bytes() + b"tamper")
        run_desktop_once(spool, launch=lambda *_: pytest.fail("tampered installer was launched"), ready=None)

    broker = DesktopSandboxBroker(spool, start, timeout=5)
    with pytest.raises(SandboxUnavailable, match="暂存安装器发生变化"):
        broker.launch(request_path, output)
    assert not output.exists()


def test_unconfirmed_teardown_retains_installer_without_guest_identity(spool, guest):
    _, request_path, installer, output = guest

    def launch(_request, _output):
        raise SandboxUnavailable("fixture teardown unconfirmed")

    broker = DesktopSandboxBroker(spool, lambda: run_desktop_once(spool, launch=launch, ready=None), timeout=5)
    with pytest.raises(SandboxUnavailable, match="teardown unconfirmed"):
        broker.launch(request_path, output)
    staged, = (spool / "work").glob(f"*/input/{installer.name}")
    assert staged.read_bytes() == installer.read_bytes()
    receipt, = (spool / "results").glob("*.json")
    assert "guest_id" not in json.loads(receipt.read_bytes()) and not output.exists()


def test_successful_teardown_with_incomplete_measurement_does_not_sign_guest(spool, guest):
    _, request_path, _, output = guest

    def launch(_request, target):
        target.mkdir()
        (target / "measurement.json").write_text("{}", encoding="utf8")
        return "fixture-guest-without-measurements"

    broker = DesktopSandboxBroker(spool, lambda: run_desktop_once(spool, launch=launch, ready=None), timeout=5)
    with pytest.raises(SandboxUnavailable, match="测量与本轮请求不一致"):
        broker.launch(request_path, output)
    receipt, = (spool / "results").glob("*.json")
    assert "guest_id" not in json.loads(receipt.read_bytes()) and not output.exists()


@pytest.mark.parametrize("tamper", ["job", "measurement"])
def test_broker_rejects_unmatched_or_rewritten_result(spool, guest, tamper):
    _, request_path, _, output = guest

    def start():
        run_desktop_once(spool, launch=_offline_guest, ready=None)
        if tamper == "job":
            result, = (spool / "results").glob("*.json")
            body = json.loads(result.read_bytes())
            body["job_id"] = uuid4().hex
            result.write_text(json.dumps(body), encoding="utf-8")
        else:
            measurement, = (spool / "work").glob("*/result/measurement.json")
            measurement.write_bytes(measurement.read_bytes() + b"\n")

    broker = DesktopSandboxBroker(spool, start, timeout=5)
    with pytest.raises(SandboxUnavailable, match="回执与本次请求不一致|测量内容变化"):
        broker.launch(request_path, output)
    assert not output.exists()


def test_spool_must_be_preprovisioned_at_a_local_absolute_path(tmp_path):
    with pytest.raises(ValueError, match="绝对路径"):
        DesktopSandboxBroker(tmp_path.relative_to(tmp_path) / "relative", lambda: None, timeout=5)
    with pytest.raises(OSError):
        DesktopSandboxBroker(tmp_path / "missing", lambda: None, timeout=5)
        pytest.fail("a missing spool was implicitly provisioned")
