"""Test controller wire handling without launching a guest or installer."""
import hashlib
import io
import json
import sys
from pathlib import Path
from tempfile import TemporaryFile

import pytest

from forchat import installed_controller as controller
from forchat.installed_delivery import installed_plan_digest, isolated_case_identity


_PNG = b"\x89PNG\r\n\x1a\n" + b"test"
_SHOT = "artifacts/" + hashlib.sha256(_PNG).hexdigest() + ".png"


@pytest.fixture
def request_data(tmp_path):
    installer = tmp_path / "Setup.exe"
    binary = bytearray(68)
    binary[:2], binary[60:64], binary[64:] = b"MZ", (64).to_bytes(4, "little"), b"PE\0\0"
    installer.write_bytes(binary)
    renderer = "resources/app/index.html"
    manifest = {
        "installer": str(installer),
        "installer_sha256": hashlib.sha256(binary).hexdigest(),
        "source_commit": "a" * 40,
        "candidate": "sample-candidate",
        "renderer_entry": renderer,
        "payload": {"app.exe": "b" * 64, renderer: "c" * 64},
    }
    plan = {"case": "start", "restart": True, "steps": [
        {"op": "click", "selector": "button"}, {"op": "visible", "selector": "main"},
    ]}
    return {"identity": isolated_case_identity("backup-lab", "installed-test", "d" * 32,
                                               manifest, installed_plan_digest(plan)),
            "manifest": manifest, "plan": plan, "exe": "app.exe", "database": "data.db", "env": {}}


def _measurement():
    return {"installed": "C:/Temporary/app.exe", "profile": "C:/Temporary/profile",
            "database": "C:/Temporary/profile/data.db", "visits": [11, 12], "startup_processes": [],
            "assertions": [{"status": "passed", "screenshot": _SHOT}], "ok": True}


def _guest(request_path, output):
    staged = json.loads(request_path.read_text(encoding="utf8"))
    installer = request_path.parent / staged["manifest"]["installer"]
    assert hashlib.sha256(installer.read_bytes()).hexdigest() == staged["identity"]["installer_sha256"]
    assert installer.name == "setup.exe"
    assert {p.name for p in request_path.parent.iterdir()} == {"setup.exe", "request.json"}
    (output / "artifacts").mkdir(parents=True)
    (output / _SHOT).write_bytes(_PNG)
    (output / "measurement.json").write_text(
        json.dumps({"identity": staged["identity"], "measurement": _measurement()}), encoding="utf8",
    )
    return "windows-lab-instance"


def test_registered_controller_carries_exact_bytes_and_rebinds_screenshot(request_data, monkeypatch):
    target = {"host": "backup", "username": "Test User", "identityFile": "key", "knownHostsFile": "known",
              "controllerPath": "C:/ForChat Controller/run.cmd"}
    monkeypatch.setattr(controller, "pinned_ssh_argv", lambda settings: ["ssh", "-l", settings["username"], settings["host"]])

    checked = []

    def roundtrip(command, incoming, outgoing, _timeout):
        assert command == ["ssh", "-l", "Test User", "backup",
                           'cmd.exe /d /s /c ""C:\\ForChat Controller\\run.cmd""']
        controller.serve_case(incoming, outgoing, _guest, ready=lambda: checked.append("ready"))

    monkeypatch.setattr(controller, "_exchange", roundtrip)
    pictures = []

    def capture(name, image):
        pictures.append((name, image))
        return "artifacts/host-proof.png"

    result = controller.exercise_over_ssh(target, request_data, capture)
    assert checked == ["ready"]
    assert result["proof"] == {"request": request_data["identity"], "guest_id": "windows-lab-instance",
                               "platform": "win32", "destroyed": True}
    assert pictures == [(Path(_SHOT).name, _PNG)]
    assert result["measurement"]["assertions"][0]["screenshot"] == "artifacts/host-proof.png"


def test_unavailable_guest_does_not_send_installer(request_data, monkeypatch):
    settings = {"host": "backup", "username": "test", "identityFile": "key", "knownHostsFile": "known",
                "controllerPath": "C:/Controller/run.cmd"}
    monkeypatch.setattr(controller, "pinned_ssh_argv", lambda _settings: ["ssh"])
    monkeypatch.setattr(controller, "_write_request", lambda *_: pytest.fail("staged the installer"))

    def unavailable(_command, incoming, outgoing, _timeout):
        assert controller._read_record(incoming) == {"probe": "sandbox-ready"}
        outgoing.write(controller._encoded({"ready": False}))

    monkeypatch.setattr(controller, "_exchange", unavailable)
    with pytest.raises(ValueError, match="未确认"):
        controller.exercise_over_ssh(settings, request_data, lambda *_: pytest.fail("captured"))


@pytest.mark.parametrize("damage", ["truncate", "append", "change"])
def test_changed_installer_never_reaches_sandbox(request_data, damage):
    stream = io.BytesIO()
    controller._write_request(stream, request_data)
    payload = stream.getvalue()
    if damage == "truncate":
        payload = payload[:-1]
    elif damage == "append":
        payload += b"extra"
    else:
        payload = payload[:-1] + b"X"
    with pytest.raises(ValueError, match="安装器"):
        controller.serve_case(io.BytesIO(payload), io.BytesIO(), lambda *_: pytest.fail("launched"))


@pytest.mark.parametrize("damage", ["append", "change", "truncated", "repeat", "different-request"])
def test_bad_output_never_reaches_host_capture(request_data, damage):
    entries = [{"path": _SHOT, "bytes": len(_PNG)}]
    result = {"identity": request_data["identity"], "measurement": _measurement(),
              "guest_id": "guest-1", "screenshots": entries}
    payload = _PNG
    if damage == "append":
        payload += b"extra"
    elif damage == "change":
        payload = payload[:-1] + b"X"
    elif damage == "truncated":
        payload = payload[:-1]
    elif damage == "repeat":
        entries.append(dict(entries[0]))
    else:
        result["identity"] = {**result["identity"], "request_id": "e" * 32}
    stream = io.BytesIO(controller._encoded(result) + payload)
    with pytest.raises(ValueError, match="截图|回执"):
        controller._read_response(stream, request_data, lambda *_: pytest.fail("captured"))


def test_process_transfer_preserves_binary_and_limits_receive():
    binary = bytes(range(256)) * 300
    command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
    with TemporaryFile() as incoming, TemporaryFile() as outgoing:
        incoming.write(binary)
        incoming.seek(0)
        controller._exchange(command, incoming, outgoing, timeout=5)
        outgoing.seek(0)
        assert outgoing.read() == binary


def test_process_transfer_rejects_data_over_wire_limit(monkeypatch):
    monkeypatch.setattr(controller, "_RESULT_LIMIT", 32)
    monkeypatch.setattr(controller, "_JSON_LIMIT", 32)
    command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes(100))"]
    with TemporaryFile() as incoming, TemporaryFile() as outgoing:
        with pytest.raises(ValueError, match="传输上限"):
            controller._exchange(command, incoming, outgoing, timeout=5)
        assert outgoing.tell() == 0
