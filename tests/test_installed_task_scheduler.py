"""Validate the fixed local Task Scheduler handoff without changing Windows."""
import pytest

from forchat import installed_task_scheduler as scheduler
from forchat.subproc import SandboxUnavailable


_SID = "S-1-5-21-10-20-30-1001"


@pytest.fixture
def task(tmp_path):
    runtime = tmp_path / "Windows Runtime"
    runtime.mkdir()
    (runtime / "pythonw.exe").write_bytes(b"trusted fixture")
    queue = tmp_path / "desktop-queue"
    queue.mkdir()
    return runtime, queue, tmp_path / "wsb.exe", 90


def test_task_uses_verified_fixed_interactive_action(task, monkeypatch):
    seen = []
    definition = scheduler.desktop_task_xml(*task, _SID)

    def system_call(executable, *args):
        seen.append((executable, *args))
        if executable == "whoami.exe":
            return f'"Local\\Reviewer","{_SID}"\r\n'.encode("utf-16-le")
        if args[0] == "/Query":
            return definition.encode("utf-16")
        return b""

    monkeypatch.setattr(scheduler, "_system_tool", system_call)
    scheduler.start_registered_desktop_task(r"\ForChat\NativeReview", *task)
    assert seen == [
        ("schtasks.exe", "/Query", "/TN", r"\ForChat\NativeReview", "/XML"),
        ("whoami.exe", "/user", "/fo", "csv", "/nh"),
        ("schtasks.exe", "/Run", "/TN", r"\ForChat\NativeReview"),
    ]
    assert "InteractiveToken" in definition
    assert "LeastPrivilege" in definition
    assert "pythonw.exe" in definition


def test_redirected_schtasks_xml_can_mislabel_narrow_output_as_utf16(task):
    definition = scheduler.desktop_task_xml(*task, _SID)
    redirected = b'<?xml version="1.0" encoding="UTF-16"?>\r\r\n' + definition.encode("utf-8")
    scheduler._validate_task(redirected, *task, _SID)


@pytest.mark.parametrize("mutation", ["different-user", "highest", "session-zero", "trigger", "different-command",
                                      "disabled", "retrigger"])
def test_task_refuses_mismatched_setup_before_start(task, monkeypatch, mutation):
    definition = scheduler.desktop_task_xml(*task, _SID)
    if mutation == "different-user":
        definition = definition.replace(_SID, _SID.replace("-1001", "-1002"))
    elif mutation == "highest":
        definition = definition.replace("LeastPrivilege", "HighestAvailable")
    elif mutation == "session-zero":
        definition = definition.replace("InteractiveToken", "S4U")
    elif mutation == "trigger":
        definition = definition.replace("<Triggers />", "<Triggers><LogonTrigger /></Triggers>")
    elif mutation == "different-command":
        definition = definition.replace("pythonw.exe", "other.exe")
    elif mutation == "disabled":
        definition = definition.replace("<Settings>", "<Settings><Enabled>false</Enabled>")
    else:
        definition = definition.replace("<Settings>", "<Settings><RestartOnFailure /></Settings>")

    def system_call(executable, *args):
        if executable == "whoami.exe":
            return f'"reviewer","{_SID}"'.encode()
        assert "/Run" not in args
        return definition.encode()

    monkeypatch.setattr(scheduler, "_system_tool", system_call)
    with pytest.raises(SandboxUnavailable, match="任务"):
        scheduler.start_registered_desktop_task(r"\ForChat\NativeReview", *task)


def test_session_zero_is_denied_before_native_gui(monkeypatch):
    class CurrentSession:
        argtypes = None
        restype = None

        def __call__(self, _pid, pointer):
            pointer._obj.value = 0
            return 1

    class Kernel:
        ProcessIdToSessionId = CurrentSession()

    monkeypatch.setattr(scheduler, "platform", "win32")
    monkeypatch.setattr(scheduler.ctypes, "WinDLL", lambda *_args, **_kwargs: Kernel(), raising=False)
    with pytest.raises(SandboxUnavailable, match="Session 0"):
        scheduler.require_interactive_process()


@pytest.mark.parametrize("connected, ordinary", [(False, True), (True, False), (True, True)])
def test_only_the_active_ordinary_desktop_can_run_native_gui(monkeypatch, connected, ordinary):
    class CurrentSession:
        argtypes = None
        restype = None

        def __call__(self, _pid, pointer):
            pointer._obj.value = 1
            return 1

    class Kernel:
        ProcessIdToSessionId = CurrentSession()

    monkeypatch.setattr(scheduler, "platform", "win32")
    monkeypatch.setattr(scheduler.ctypes, "WinDLL", lambda *_args, **_kwargs: Kernel(), raising=False)
    monkeypatch.setattr(scheduler, "_active_session", lambda value: value == 1 and connected)
    monkeypatch.setattr(scheduler, "_ordinary_input_desktop", lambda: ordinary)
    if connected and ordinary:
        assert scheduler.require_interactive_process() == 1
    else:
        with pytest.raises(SandboxUnavailable, match="未锁定"):
            scheduler.require_interactive_process()
