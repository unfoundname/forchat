"""Windows remains the authority for screen sharing and input. No unattended desktop access."""

import time
from types import SimpleNamespace

import pytest

from forchat import remote_desktop as desk

REQUEST = {
    "action": "desktop",
    "operation": "request",
    "projectId": "test-1",
    "invitation": "a" * 32,
    "mode": "view",
    "device": "QA-1",
}


def test_approval_is_short_lived_one_use_and_cannot_be_upgraded(monkeypatch):
    tick = [1.0]
    monkeypatch.setattr(desk, "monotonic", lambda: tick[0])
    monkeypatch.setattr(desk, "session_number", lambda: 7)
    consent = desk.DesktopConsent()
    assert consent.handle(REQUEST)["status"] == "pending"
    open_request = {**REQUEST, "operation": "open"}
    with pytest.raises(ValueError):
        consent.handle(open_request)
    assert "session" not in consent.state()
    with pytest.raises(ValueError):
        consent.decide("b" * 32, "allow")
    with pytest.raises(ValueError):
        consent.handle({**REQUEST, "invitation": "c" * 32})
    consent.decide("a" * 32, "allow")
    with pytest.raises(ValueError):
        consent.handle(dict(open_request, mode="control"))
    with pytest.raises(ValueError):
        consent.handle(dict(open_request, projectId="test-2"))
    assert consent.handle(open_request)["session"] == 7
    with pytest.raises(ValueError):
        consent.handle(open_request)
    consent.decide("a" * 32, "end")
    assert consent.handle(dict(REQUEST, operation="check"))["status"] == "ended"
    consent.handle(dict(REQUEST, invitation="c" * 32))
    tick[0] += 150
    assert consent.state()["status"] == "expired"
    with pytest.raises(ValueError):
        consent.decide("c" * 32, "allow")


def test_view_and_control_are_separate_windows_invocations():
    assert desk.desktop_arguments("pc.local", 14, "view") == [
        "/v:pc.local",
        "/shadow:14",
        "/prompt",
        "/public",
    ]
    assert desk.desktop_arguments("pc.local", 14, "control")[-1] == "/control"
    for arg in [("pc /control", 14, "view"), ("pc", True, "view"), ("pc", 0, "view"), ("pc", 1, "other")]:
        with pytest.raises(ValueError):
            desk.desktop_arguments(*arg)


def test_user_revocation_closes_only_the_approved_client(monkeypatch):
    monkeypatch.setattr(desk, "session_number", lambda: 6)
    monkeypatch.setattr(desk, "POLL_SECONDS", 0.03)
    consent = desk.DesktopConsent()
    opened = []
    killed = []
    proc = SimpleNamespace(poll=lambda: None, wait=lambda **kw: 0)
    monkeypatch.setattr(desk, "launch", lambda *args: (opened.append(args), proc)[1])
    monkeypatch.setattr(desk, "desktop_program", lambda: "mstsc.exe")
    monkeypatch.setattr(desk.processes, "kill_tree", killed.append)
    monkeypatch.setattr(desk.processes, "release", lambda _: None)
    client = desk.DesktopClient("pc.local", "test-1", consent.handle)
    client.request("control")
    try:
        assert client.state()["status"] == "pending" and not opened
        with pytest.raises(ValueError):
            client.open()
        invitation = consent.state()["invitation"]
        consent.decide(invitation, "allow")
        wait_until(lambda: client.state()["status"] == "approved")
        assert not opened
        client.open()
        assert opened == [("pc.local", 6, "control")]
        assert client.state()["status"] == "window"
        consent.decide(invitation, "end")
        wait_until(lambda: client.state()["status"] == "ended")
        assert killed == [proc]
    finally:
        client.close()


def wait_until(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)
