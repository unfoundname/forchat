"""Test the inbox Sandbox lifecycle without starting a host or guest application."""
from contextlib import contextmanager
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from forchat import installed_windows_legacy as legacy
from forchat.installed_guest import guest_failure_path
from forchat.subproc import SandboxUnavailable


_LAUNCHER_PID, _CLIENT_PID, _MAIN, _DIALOG = 100, 200, 300, 400
_CONFIG = "<Configuration><Networking>Disable</Networking></Configuration>"
_DISCARD = "是否确定要关闭 Windows 沙盒? 关闭 Windows 沙盒后，其所有内容都将被放弃并永久丢失。"


class Fixture:
    def __init__(self, tmp_path, monkeypatch):
        self.executable = tmp_path / "WindowsSandbox.exe"
        self.executable.write_bytes(b"fixture, never executed")
        self.measurement = tmp_path / "result" / "measurement.json"
        self.measurement.parent.mkdir()
        self.calls = []
        self.running = False
        self.foreign = False
        self.parent = _LAUNCHER_PID
        self.creation = 1001
        self.publish = True
        self.failure = None
        self.dialog_owner = _MAIN
        self.confirm = True
        self.tamper = False
        self.clock = 0.0
        monkeypatch.setattr(legacy, "platform", "win32")
        monkeypatch.setattr(legacy, "monotonic", self.tick)
        monkeypatch.setattr(legacy, "sleep", lambda _: None)
        monkeypatch.setattr(legacy, "_STOP_SECONDS", 2)
        monkeypatch.setattr(legacy, "_members", self.members)
        monkeypatch.setattr(legacy, "_owned", self.owned)
        monkeypatch.setattr(legacy, "_alive", lambda _: self.running)
        monkeypatch.setattr(legacy, "_windows", self.windows)
        monkeypatch.setattr(legacy, "_request_close", self.close)
        monkeypatch.setattr(legacy, "_confirm_discard", self.discard)
        monkeypatch.setattr(legacy.processes, "spawn", self.spawn)
        monkeypatch.setattr(legacy.processes, "release", lambda _: self.calls.append("release"))
        monkeypatch.setattr(legacy.processes, "kill_tree", lambda _: pytest.fail("unexpected force-stop"))

    def tick(self):
        self.clock += .1
        return self.clock

    def members(self):
        if self.foreign:
            return {999: (12, "windowssandboxclient.exe")}
        if self.running:
            return {_LAUNCHER_PID: (1, "windowssandbox.exe"), _CLIENT_PID: (self.parent, "windowssandboxclient.exe")}
        return {}

    @contextmanager
    def owned(self, pid, expected):
        assert expected == (
            self.executable if pid == _LAUNCHER_PID else self.executable.with_name("WindowsSandboxClient.exe")
        )
        self.calls.append(("pin", pid))
        yield legacy._ProcessRef(pid, 1000 if pid == _LAUNCHER_PID else self.creation, pid)
        self.calls.append(("unpin", pid))

    def spawn(self, argv, **options):
        from pathlib import Path

        assert argv[0] == str(self.executable) and len(argv) == 2
        config = Path(argv[1])
        assert config.suffix == ".wsb" and config.read_text(encoding="utf8") == _CONFIG
        assert options["scrub"] and options["cwd"] == self.executable.parent
        self.calls.append("spawn")
        self.running = True
        if self.publish:
            self.measurement.write_bytes(b"measurement fixture")
        if self.failure:
            guest_failure_path(self.measurement.parent).write_text(json.dumps(self.failure), encoding="utf-8")
        return SimpleNamespace(pid=_LAUNCHER_PID, poll=lambda: None if self.running else 0)

    def windows(self, process):
        assert process.pid == _CLIENT_PID
        result = {_MAIN: (None, "SandboxMain")}
        if "close" in self.calls:
            result[_DIALOG] = self.dialog_owner, "#32770"
        return result

    def close(self, process, hwnd):
        assert (process.pid, hwnd) == (_CLIENT_PID, _MAIN)
        self.calls.append("close")

    def discard(self, process, hwnd):
        assert (process.pid, hwnd) == (_CLIENT_PID, _DIALOG)
        self.calls.append("discard")
        if self.confirm:
            self.running = False
            if self.tamper:
                self.measurement.write_bytes(b"changed during teardown")
        return self.confirm

    def run(self, *, identity=None):
        return legacy.run_legacy_windows_sandbox(self.executable, _CONFIG, self.measurement, timeout=5,
                                                  identity=identity)


@pytest.fixture
def lifecycle(tmp_path, monkeypatch):
    return Fixture(tmp_path, monkeypatch)


@pytest.mark.parametrize("dialog_owner", [_MAIN, 0])
def test_legacy_returns_guest_id_only_after_owned_dialog_and_process_exit(lifecycle, dialog_owner):
    lifecycle.dialog_owner = dialog_owner
    result = lifecycle.run()
    assert UUID(result).version == 4
    assert not lifecycle.running
    assert lifecycle.calls == [
        "spawn", ("pin", _LAUNCHER_PID), ("pin", _CLIENT_PID), "close", "discard",
        ("unpin", _CLIENT_PID), ("unpin", _LAUNCHER_PID), "release",
    ]


@pytest.mark.parametrize(("change", "value", "error"), [
    ("foreign", True, "已有人使用"),
    ("parent", 999, "进程归属不唯一"),
    ("creation", 999, "由本轮启动"),
    ("publish", False, "测量超时"),
    ("confirm", False, "完全退出"),
    ("dialog_owner", 999, "完全退出"),
    ("tamper", True, "关闭期间发生变化"),
])
def test_legacy_does_not_report_guest_for_ambiguous_or_unfinished_session(lifecycle, change, value, error):
    setattr(lifecycle, change, value)
    with pytest.raises(SandboxUnavailable, match=error):
        lifecycle.run()
    if change in {"foreign", "parent", "creation", "dialog_owner"}:
        assert "discard" not in lifecycle.calls
    if change == "foreign":
        assert not lifecycle.calls
    if change == "publish":
        assert "discard" in lifecycle.calls and not lifecycle.running


def test_legacy_refuses_preexisting_measurement(lifecycle):
    lifecycle.measurement.write_bytes(b"old result")
    with pytest.raises(SandboxUnavailable, match="独立的测量路径"):
        lifecycle.run()
    assert not lifecycle.calls


def test_legacy_failure_marker_surfaces_only_after_owned_guest_cleanup(lifecycle):
    identity = {"request_id": "a" * 32}
    lifecycle.failure = {"identity": identity, "error": "fixture guest logging failure"}
    lifecycle.publish = False
    with pytest.raises(SandboxUnavailable, match="来宾安装测量失败.*fixture guest logging failure"):
        lifecycle.run(identity=identity)
    assert not lifecycle.running and "discard" in lifecycle.calls
    assert not lifecycle.measurement.exists()


def test_legacy_progress_marker_explains_timeout_without_signing_anything(lifecycle):
    identity = {"request_id": "a" * 32}
    lifecycle.failure = {"identity": identity, "stage": "installer_verified"}
    lifecycle.publish = False
    with pytest.raises(SandboxUnavailable, match="测量超时.*尚未进入安装测量"):
        lifecycle.run(identity=identity)
    assert not lifecycle.running and "discard" in lifecycle.calls
    assert not lifecycle.measurement.exists()


@pytest.mark.parametrize("defect", [None, "other-pid", "unrelated-text", "wrong-control-id", "wrong-parent"])
def test_discard_posts_only_the_owned_confirmed_idok(monkeypatch, defect):
    client = legacy._ProcessRef(_CLIENT_PID, 4, 40)
    calls = []
    controls = {10: ("Button", "确定"), 11: ("Button", "取消"), 12: ("Static", _DISCARD)}
    if defect == "unrelated-text":
        controls[12] = "Static", "确定关闭这个窗口?"

    def children(_dialog, visit, _data):
        for hwnd in controls:
            visit(hwnd, 0)

    def post(*args):
        calls.append(args)
        return True

    monkeypatch.setattr(legacy, "_user", SimpleNamespace(
        IsWindowEnabled=lambda _: True, IsWindowVisible=lambda _: True,
        GetDlgItem=lambda _, index: 9 + index,
        GetParent=lambda hwnd: 999 if defect == "wrong-parent" and hwnd == 10 else _DIALOG,
        GetDlgCtrlID=lambda hwnd: 3 if defect == "wrong-control-id" and hwnd == 10 else hwnd - 9,
        GetClassNameW=object(), EnumChildWindows=children, PostMessageW=post,
    ), raising=False)
    monkeypatch.setattr(legacy, "_WindowCallback", lambda callback: callback, raising=False)
    monkeypatch.setattr(legacy, "_pid", lambda hwnd: 999 if defect == "other-pid" and hwnd == 10 else client.pid)
    monkeypatch.setattr(legacy, "_alive", lambda _: True)
    monkeypatch.setattr(legacy, "_window_string", lambda _, hwnd: controls[hwnd][0])
    monkeypatch.setattr(legacy, "_control_text", lambda hwnd: controls[hwnd][1])
    assert legacy._confirm_discard(client, _DIALOG) is (defect is None)
    assert calls == ([(_DIALOG, legacy._WM_COMMAND, 1, 10)] if defect is None else [])
