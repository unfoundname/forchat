"""Offline coverage of the Windows guest staging and measurement boundary."""
import hashlib
import json
import os
import subprocess

import pytest

from forchat import installed_guest
from forchat.installed_delivery import (
    installed_plan_digest,
    installer_digest,
    isolated_case_identity,
)


@pytest.fixture
def guest(tmp_path, monkeypatch):
    monkeypatch.setattr(installed_guest, "platform", "win32")
    source = tmp_path / "staged"
    source.mkdir()
    installer = source / "setup.exe"
    header = bytearray(64)
    header[:2] = b"MZ"
    header[60:64] = len(header).to_bytes(4, "little")
    installer.write_bytes(header + b"PE\0\0" + b"guest fixture, never launched")
    manifest = {
        "candidate": "candidate-1",
        "source_commit": "a" * 40,
        "installer": installer.name,
        "installer_sha256": installer_digest(installer),
        "renderer_entry": "resources/app/out/index.html",
        "payload": {"App.exe": "b" * 64, "resources/app/out/index.html": "c" * 64},
    }
    plan = {"case": "launch", "restart": True, "steps": [
        {"op": "click", "role": "button", "name": "Preferences"},
        {"op": "visible", "role": "heading", "name": "Preferences"},
    ]}
    identity = isolated_case_identity("approved-guest", "installed-test", "d" * 32,
                                      manifest, installed_plan_digest(plan))
    request = {"identity": identity, "manifest": manifest, "plan": plan,
               "exe": "App.exe", "database": "state.db", "env": {"APP_MODE": "testing"}}
    request_path = source / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    return request, request_path, installer, tmp_path / "results"


def _record(folder, exe, db, manifest, plan, capture, *, okay=True):
    executable = folder / "installed" / exe
    profile = folder / "profile"
    renderer = (executable.parent / manifest["renderer_entry"]).as_uri() + "#settings"
    processes = [{"pid": pid, "executable": str(executable), "renderer_url": renderer}
                 for pid in (100, 101)]
    result = {"ok": okay, "visits": [100, 101], "startup_processes": processes,
              "installed": str(executable), "profile": str(profile), "database": str(profile / db)}
    result["assertions"] = [
        {"step": index, "visit": visit, "expected": step, "status": "passed" if okay else "failed",
         "screenshot": capture("ignored.png", b"\x89PNG\r\n\x1a\nfixture screenshot")}
        for visit in (1, 2)
        for index, step in enumerate(plan["steps"], 1)
    ]
    return result


@pytest.mark.parametrize("okay", [True, False])
def test_guest_writes_real_measurement_and_hashed_screenshot_without_proof(guest, monkeypatch, okay):
    request, request_path, installer, output = guest

    def exercise(manifest, folder, exe, db, env, plan, capture):
        assert manifest == {**request["manifest"], "installer": str(installer)}
        assert installer_digest(installer) == request["identity"]["installer_sha256"]
        assert plan == request["plan"]
        assert (exe, db, env) == ("App.exe", "state.db", {"APP_MODE": "testing"})
        assert not folder.is_relative_to(output) and not folder.is_relative_to(request_path.parent)
        assert not output.exists()
        return _record(folder, exe, db, manifest, plan, capture, okay=okay)

    monkeypatch.setattr(installed_guest, "exercise_installer", exercise)
    assert installed_guest.main([str(request_path), str(output)]) == 0
    reply = json.loads((output / "measurement.json").read_text(encoding="utf-8"))
    assert set(reply) == {"identity", "measurement"}
    assert reply["identity"] == request["identity"]
    assert reply["measurement"]["ok"] is okay
    shots = list((output / "artifacts").iterdir())
    assert len(shots) == 1
    assert hashlib.sha256(shots[0].read_bytes()).hexdigest() == shots[0].stem
    assert {row["screenshot"] for row in reply["measurement"]["assertions"]} == {
        shots[0].relative_to(output).as_posix(),
    }
    assert not (output / "installed").exists()
    assert installed_guest.guest_diagnostic_stage(output, request["identity"]) == "exercise_started"


def test_guest_reports_ordered_stages_around_the_actual_installer_digest(guest, monkeypatch):
    _, request_path, _, output = guest
    sequence = []
    write_diagnostic = installed_guest._write_guest_diagnostic

    def diagnostic(path, identity, **fields):
        sequence.append(fields["stage"])
        return write_diagnostic(path, identity, **fields)

    def digest(path):
        sequence.append("installer_digest")
        return installer_digest(path)

    def exercise(manifest, folder, exe, db, _env, plan, capture):
        sequence.append("exercise")
        return _record(folder, exe, db, manifest, plan, capture)

    monkeypatch.setattr(installed_guest, "_write_guest_diagnostic", diagnostic)
    monkeypatch.setattr(installed_guest, "installer_digest", digest)
    monkeypatch.setattr(installed_guest, "exercise_installer", exercise)
    assert installed_guest.main([str(request_path), str(output)]) == 0
    assert sequence == ["request_validated", "installer_digest", "installer_verified", "exercise_started",
                        "exercise", "installer_digest"]


def test_valid_guest_failure_writes_only_bound_redacted_diagnostic(guest, monkeypatch):
    request, request_path, _, output = guest
    request["env"]["TOKEN"] = "fixture-private-token"
    request_path.write_text(json.dumps(request), encoding="utf-8")

    def exercise(*_):
        raise ModuleNotFoundError("guest dependency missing\nfixture-private-token " + "x" * 1800 + "discard")

    monkeypatch.setattr(installed_guest, "exercise_installer", exercise)
    assert installed_guest.main([str(request_path), str(output)]) == 1
    assert not output.exists()
    failure = installed_guest.guest_failure_path(output)
    assert failure.parent == output.parent and failure.name == "results.failure.json"
    record = json.loads(failure.read_bytes())
    assert set(record) == {"identity", "error"} and record["identity"] == request["identity"]
    assert record["error"].startswith("ModuleNotFoundError: guest dependency missing «redacted»")
    assert len(record["error"]) == installed_guest._FAILURE_TEXT_LIMIT
    assert "\n" not in record["error"] and "discard" not in record["error"]


@pytest.mark.parametrize("defect", [
    "source-commit", "installer-hash", "plan", "installer-path", "installer-bytes",
    "payload-escape", "payload-alias", "database-escape", "windows-device", "extra-proof", "hardlink",
])
def test_mismatched_or_unsafe_requests_stop_before_install(guest, monkeypatch, defect):
    request, request_path, installer, output = guest
    if defect == "source-commit":
        request["manifest"]["source_commit"] = "f" * 40
    elif defect == "installer-hash":
        request["manifest"]["installer_sha256"] = "f" * 64
    elif defect == "plan":
        request["plan"]["steps"][-1]["name"] = "Changed expectations"
    elif defect == "installer-path":
        request["manifest"]["installer"] = "../setup.exe"
    elif defect == "installer-bytes":
        installer.write_bytes(installer.read_bytes() + b"changed")
    elif defect == "payload-escape":
        request["manifest"]["payload"]["..\\elsewhere.dll"] = "f" * 64
    elif defect == "payload-alias":
        request["manifest"]["payload"]["app.EXE"] = "f" * 64
    elif defect == "database-escape":
        request["database"] = "..\\state.db"
    elif defect == "windows-device":
        request["manifest"]["payload"]["resources/CON.txt"] = "f" * 64
    elif defect == "extra-proof":
        request["proof"] = {"destroyed": True}
    else:
        os.link(installer, installer.with_name("also.exe"))
    request_path.write_text(json.dumps(request), encoding="utf-8")
    monkeypatch.setattr(installed_guest, "exercise_installer", lambda *_: pytest.fail("unsafe launch"))
    assert installed_guest.main([str(request_path), str(output)]) == 1
    assert not output.exists()
    assert installed_guest.guest_failure_path(output).is_file() == (defect in {"hardlink", "installer-bytes"})


def test_guest_refuses_non_windows_and_overlapping_or_reused_output(guest, monkeypatch):
    _, request_path, _, output = guest
    monkeypatch.setattr(installed_guest, "exercise_installer", lambda *_: pytest.fail("unsafe launch"))
    for bad_output in (request_path.parent / "result", output):
        if bad_output == output:
            output.mkdir()
        assert installed_guest.main([str(request_path), str(bad_output)]) == 1
        assert not (bad_output / "measurement.json").exists()
    monkeypatch.setattr(installed_guest, "platform", "linux")
    assert installed_guest.main([str(request_path), str(output.parent / "non-windows")]) == 1


def test_guest_never_publishes_fake_pass_with_only_one_process(guest, monkeypatch):
    _, request_path, _, output = guest

    def exercise(manifest, folder, exe, db, _env, plan, capture):
        row = _record(folder, exe, db, manifest, plan, capture)
        return {**row, "visits": [100, 100]}

    monkeypatch.setattr(installed_guest, "exercise_installer", exercise)
    assert installed_guest.main([str(request_path), str(output)]) == 1
    assert not output.exists()


def test_guest_refuses_linked_input_or_output_parent_before_install(guest, monkeypatch):
    _, request_path, _, output = guest
    link = output.parent / "linked"
    if os.name == "nt":
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(request_path.parent)],
            capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        if result.returncode:
            pytest.skip("test filesystem cannot create a Windows directory junction")
    else:
        link.symlink_to(request_path.parent, target_is_directory=True)
    monkeypatch.setattr(installed_guest, "exercise_installer", lambda *_: pytest.fail("unsafe launch"))
    assert installed_guest.main([str(link / request_path.name), str(output)]) == 1
    assert installed_guest.main([str(request_path), str(link / "output")]) == 1
    assert not output.exists() and not (link / "output").exists()


def test_guest_does_not_publish_measurement_if_installer_changes_during_run(guest, monkeypatch):
    _, request_path, installer, output = guest

    def exercise(manifest, folder, exe, db, _env, plan, capture):
        result = _record(folder, exe, db, manifest, plan, capture)
        installer.write_bytes(installer.read_bytes() + b"changed after startup")
        return result

    monkeypatch.setattr(installed_guest, "exercise_installer", exercise)
    assert installed_guest.main([str(request_path), str(output)]) == 1
    assert not output.exists()
