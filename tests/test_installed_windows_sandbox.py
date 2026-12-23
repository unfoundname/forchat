"""Exercise the Windows Sandbox lifecycle with fake host processes and guest data."""
from __future__ import annotations

import hashlib
import json
import os
from io import BytesIO
from pathlib import Path, PureWindowsPath
from subprocess import TimeoutExpired
from uuid import UUID
from xml.etree.ElementTree import fromstring

import pytest
from test_installed_guest import _record
from test_installed_guest import guest as guest

from forchat import installed_windows_sandbox as sandbox
from forchat.installed_guest import guest_failure_path
from forchat.subproc import SandboxUnavailable

_OTHER_GUEST = "12345678-1234-1234-1234-123456789abc"


class Viewer:
    def __init__(self, finished=False, exit_code=0):
        self.finished = finished
        self.exit_code = exit_code

    def poll(self):
        return self.exit_code if self.finished else None

    def wait(self, *, timeout):
        assert timeout > 0
        self.finished = True
        return 0


class FakeSandbox:
    def __init__(self, guest, monkeypatch):
        self.request, self.request_path, _, self.output = guest
        self.runtime = self.output.parent / "runtime & trusted"
        (self.runtime / "forchat").mkdir(parents=True)
        (self.runtime / "python.exe").write_bytes(b"fixture, not executed")
        (self.runtime / "forchat" / "installed_guest.py").write_text("fixture", encoding="utf-8")
        self.wsb = self.output.parent / "controller" / "wsb.exe"
        self.wsb.parent.mkdir()
        self.wsb.write_bytes(b"fixture, not executed")
        self.inbox = None
        self.guest_id = None
        self.active = []
        self.calls = []
        self.fail_stop = False
        self.fail_start = False
        self.fail_viewer = False
        self.handoff = False
        self.session_replaced = None
        self.connected_checks = 0
        self.connect_list_timeouts = set()
        self.initial_list_timeouts = set()
        self.initial_checks = 0
        self.invalid_listing_at = None
        self.wrong_identity = False
        self.bad_image = False
        self.too_many_assertions = False
        self.okay = True
        self.failure = None
        self.failure_while_stopping = False
        monkeypatch.setattr(sandbox, "platform", "win32")
        monkeypatch.setattr(sandbox, "_SESSION_POLL_SECONDS", .01)
        monkeypatch.setattr(sandbox, "_wsb", self.command)
        monkeypatch.setattr(sandbox.processes, "spawn", self.connect)
        monkeypatch.setattr(sandbox.processes, "kill_tree", lambda p: p.wait(timeout=1))
        monkeypatch.setattr(sandbox.processes, "release", lambda p: None)

    def command(self, wsb, verb, *args, timeout):
        assert wsb == self.wsb and timeout > 0
        self.calls.append((verb, args[1] if args else None))
        if verb == "list":
            if ("connect", self.guest_id) in self.calls:
                self.connected_checks += 1
                if self.connected_checks == 2:
                    if self.session_replaced is not None:
                        self.active = self.session_replaced
                    elif self.handoff:
                        self.publish_measurement()
                if self.connected_checks in self.connect_list_timeouts:
                    raise sandbox._SessionListTimeout("Windows Sandbox list 超时")
                if self.connected_checks == self.invalid_listing_at:
                    return b"not JSON"
            else:
                self.initial_checks += 1
                if self.initial_checks in self.initial_list_timeouts:
                    raise sandbox._SessionListTimeout("Windows Sandbox list 超时")
            return json.dumps({"WindowsSandboxEnvironments": [{"Id": x} for x in self.active]}).encode()
        if verb == "start":
            assert args[0] == "--id" and args[2] == "--config"
            self.guest_id = args[1]
            assert UUID(self.guest_id).version == 4
            config = fromstring(args[3])
            for feature in ("vGPU", "Networking", "AudioInput", "VideoInput",
                            "PrinterRedirection", "ClipboardRedirection"):
                assert config.findtext(feature) == "Disable"
            assert config.findtext("ProtectedClient") == "Enable"
            mappings = {PureWindowsPath(node.findtext("SandboxFolder")).name: (
                Path(node.findtext("HostFolder")), node.findtext("ReadOnly"),
            ) for node in config.findall("./MappedFolders/MappedFolder")}
            assert set(mappings) == {"input", "runtime", "return"}
            assert mappings["input"] == (self.request_path.parent, "true")
            assert mappings["runtime"] == (self.runtime, "true")
            self.inbox, readonly = mappings["return"]
            assert readonly == "false" and self.inbox.is_dir()
            assert self.inbox != self.output and not self.output.exists()
            script = config.findtext("./LogonCommand/Command")
            assert "forchat.installed_guest" in script and self.request_path.name in script
            assert str(self.request_path.parent) not in script
            self.active.append(self.guest_id)
            if self.fail_start:
                raise SandboxUnavailable("fake startup failure")
        elif verb == "stop":
            assert args == ("--id", self.guest_id)
            assert not self.output.exists()
            if self.fail_stop:
                raise SandboxUnavailable("fake teardown failure")
            if self.failure_while_stopping:
                self.publish_failure()
            self.active = [item for item in self.active if item != self.guest_id]
        return b"{}"

    def connect(self, argv, **options):
        assert argv == [str(self.wsb), "connect", "--id", self.guest_id, "--raw"]
        assert options["scrub"] and options["cwd"] == self.wsb.parent
        self.calls.append(("connect", self.guest_id))
        if self.fail_viewer:
            options["stderr"].write(b"viewer blocked by fixture\n" + b"x" * 2000 + b"discard after limit")
            options["stderr"].flush()
            return Viewer(finished=True, exit_code=9)
        if self.handoff:
            return Viewer(finished=True)
        if self.failure is not None:
            self.publish_failure()
            return Viewer()
        self.publish_measurement()
        return Viewer()

    def publish_failure(self):
        body = {"identity": self.request["identity"], "error": "fixture guest installer process unavailable"}
        path = guest_failure_path(self.inbox / "result")
        if self.failure == "malformed":
            path.write_bytes(b"not JSON: unsafe fixture text")
            return
        if self.failure == "duplicate":
            path.write_text(json.dumps(body)[:-1] + ',"error":"unsafe fixture text"}', encoding="utf-8")
            return
        if self.failure == "oversized":
            body["error"] = "unsafe fixture text" * 2048
        if self.failure == "mismatched":
            body["identity"] = {**body["identity"], "request_id": "e" * 32}
            body["error"] = "unsafe fixture text"
        path.write_text(json.dumps(body), encoding="utf-8")
        if self.failure == "hardlink":
            os.link(path, path.with_name("alias.json"))

    def publish_measurement(self):
        result = self.inbox / "result"
        result.mkdir()
        (result / "artifacts").mkdir()
        guest_failure_path(result).write_text(json.dumps({"identity": self.request["identity"],
                                                         "stage": "exercise_started"}), encoding="utf-8")

        def capture(_, image):
            name = hashlib.sha256(image).hexdigest() + ".png"
            path = result / "artifacts" / name
            path.write_bytes(b"tampered" if self.bad_image else image)
            return path.relative_to(result).as_posix()

        measurement = _record(
            result / "execution", self.request["exe"], self.request["database"],
            self.request["manifest"], self.request["plan"], capture, okay=self.okay,
        )
        if self.too_many_assertions:
            measurement["assertions"] *= 32
        identity = dict(self.request["identity"])
        if self.wrong_identity:
            identity["request_id"] = "e" * 32
        (result / "measurement.json").write_text(
            json.dumps({"identity": identity, "measurement": measurement}), encoding="utf-8",
        )
        (result / "guest-unknown.exe").write_bytes(b"unexpected file, must not be copied")

    def run(self, timeout=10):
        return sandbox.run_windows_sandbox(self.request_path, self.output, self.runtime, wsb=self.wsb, timeout=timeout)


@pytest.fixture
def controller(guest, monkeypatch):
    return FakeSandbox(guest, monkeypatch)


@pytest.mark.parametrize("okay", [True, False])
def test_fresh_guest_result_is_published_only_after_its_confirmed_teardown(controller, okay):
    controller.okay = okay
    guest_id = controller.run()
    assert guest_id == controller.guest_id
    assert controller.calls == [("list", None), ("start", guest_id), ("list", None),
                                ("connect", guest_id), ("list", None), ("stop", guest_id)]
    assert not controller.active and not controller.inbox.exists()
    assert {path.name for path in controller.output.iterdir()} == {"measurement.json", "artifacts"}
    assert json.loads((controller.output / "measurement.json").read_bytes())["measurement"]["ok"] is okay


def test_preexisting_guest_and_unapproved_staged_files_never_trigger_start(controller):
    (controller.request_path.parent / "operator-data.txt").write_text("outside request", encoding="utf-8")
    with pytest.raises(SandboxUnavailable, match="只能包含"):
        controller.run()
    assert not controller.calls
    (controller.request_path.parent / "operator-data.txt").unlink()
    controller.active = [_OTHER_GUEST]
    with pytest.raises(SandboxUnavailable, match="保留现有"):
        controller.run()
    assert controller.calls == [("list", None)] and controller.active == [_OTHER_GUEST]


@pytest.mark.parametrize(("defect", "error"), [
    ("fail_start", "fake startup failure"),
    ("fail_stop", "fake teardown failure"),
    ("fail_viewer", "退出 9.*viewer blocked by fixture"),
    ("wrong_identity", "与本轮请求不一致"),
    ("bad_image", "截图不符合冻结的路径或哈希"),
    ("too_many_assertions", "断言数量"),
])
def test_incomplete_or_inexact_measurement_does_not_publish(controller, defect, error):
    setattr(controller, defect, True)
    with pytest.raises(SandboxUnavailable, match=error) as rejected:
        controller.run()
    if defect == "fail_viewer":
        assert "discard after limit" not in str(rejected.value)
    assert not controller.output.exists()
    assert [call for call in controller.calls if call[0] == "stop"] == [("stop", controller.guest_id)]


def test_successful_connector_handoff_waits_for_real_measurement(controller, monkeypatch):
    controller.handoff = True
    monkeypatch.setattr(sandbox, "_SESSION_POLL_SECONDS", .01)
    assert controller.run() == controller.guest_id
    assert controller.connected_checks >= 2
    assert (controller.output / "measurement.json").is_file()
    assert ("stop", controller.guest_id) == controller.calls[-1]


@pytest.mark.parametrize(("marker", "error"), [
    ("valid", "来宾安装测量失败.*fixture guest installer process unavailable"),
    ("malformed", "来宾失败回执不可读"),
    ("duplicate", "来宾失败回执不可读"),
    ("mismatched", "来宾失败回执与本轮请求不一致"),
    ("oversized", "来宾失败回执格式无效"),
    ("hardlink", "来宾失败回执格式无效"),
])
def test_failure_marker_requires_plain_exact_request_and_never_publishes(controller, marker, error):
    controller.failure = marker
    with pytest.raises(SandboxUnavailable, match=error) as rejected:
        controller.run()
    assert "unsafe fixture text" not in str(rejected.value)
    assert controller.calls[-1] == ("stop", controller.guest_id)
    assert not controller.active and not controller.inbox.exists() and not controller.output.exists()


def test_guest_error_after_measurement_before_teardown_never_publishes(controller):
    controller.failure_while_stopping = True
    with pytest.raises(SandboxUnavailable, match="来宾安装测量失败"):
        controller.run()
    assert controller.calls[-1] == ("stop", controller.guest_id)
    assert not controller.output.exists() and not controller.active


@pytest.mark.parametrize(("stage", "detail"), [
    (None, "未收到可核对的来宾阶段"),
    ("request_validated", "尚未核对安装器摘要"),
    ("installer_verified", "尚未进入安装测量"),
    ("exercise_started", "尚未返回测量结果"),
])
def test_milestone_only_keeps_waiting_and_explains_timeout(controller, monkeypatch, stage, detail):
    def publish_progress():
        if stage:
            path = guest_failure_path(controller.inbox / "result")
            path.write_text(json.dumps({"identity": controller.request["identity"], "stage": stage}), encoding="utf-8")

    monkeypatch.setattr(controller, "publish_measurement", publish_progress)
    with pytest.raises(SandboxUnavailable, match=f"测量超时.*{detail}"):
        controller.run(timeout=.55)
    assert controller.calls[-1] == ("stop", controller.guest_id)
    assert not controller.active and not controller.output.exists()


@pytest.mark.parametrize(("stage", "mismatched", "message"), [
    ("arbitrary string from guest", False, "来宾诊断阶段无效"),
    (["request_validated"], False, "来宾诊断阶段无效"),
    ("request_validated", True, "与本轮请求不一致"),
])
def test_unbound_or_unknown_stage_is_never_displayed_as_milestone(controller, monkeypatch, stage, mismatched, message):
    def publish_progress():
        identity = dict(controller.request["identity"])
        if mismatched:
            identity["request_id"] = "e" * 32
        path = guest_failure_path(controller.inbox / "result")
        path.write_text(json.dumps({"identity": identity, "stage": stage}), encoding="utf-8")

    monkeypatch.setattr(controller, "publish_measurement", publish_progress)
    with pytest.raises(SandboxUnavailable, match=message) as rejected:
        controller.run()
    assert "arbitrary string" not in str(rejected.value)
    assert not controller.active and not controller.output.exists()


@pytest.mark.parametrize("remaining_guests", [[], [_OTHER_GUEST]])
def test_handoff_refuses_missing_or_unknown_guest(controller, monkeypatch, remaining_guests):
    controller.handoff = True
    controller.session_replaced = remaining_guests
    monkeypatch.setattr(sandbox, "_SESSION_POLL_SECONDS", .01)
    with pytest.raises(SandboxUnavailable, match="专用来宾已退出或会话身份不一致"):
        controller.run()
    assert controller.active == remaining_guests
    assert ("stop", controller.guest_id) == controller.calls[-1]
    assert not controller.output.exists()


def test_foreign_guest_after_one_timeout_still_refuses_immediately(controller):
    controller.connect_list_timeouts = {1}
    controller.session_replaced = [_OTHER_GUEST]
    with pytest.raises(SandboxUnavailable, match="专用来宾已退出或会话身份不一致"):
        controller.run()
    assert controller.connected_checks == 2
    assert controller.active == [_OTHER_GUEST] and not controller.output.exists()
    assert controller.calls[-1] == ("stop", controller.guest_id)


def test_list_parse_error_does_not_enter_timeout_recovery(controller):
    controller.invalid_listing_at = 1
    with pytest.raises(SandboxUnavailable, match="无法确认当前会话清单"):
        controller.run()
    assert controller.connected_checks == 1
    assert not controller.output.exists()


def test_initial_discovery_retries_only_transient_list_timeout(controller):
    controller.initial_list_timeouts = {1, 3}
    assert controller.run() == controller.guest_id
    assert controller.initial_checks == 4
    assert (controller.output / "measurement.json").is_file()


def test_timeout_without_latest_exact_identity_never_publishes_existing_measurement(controller):
    controller.connect_list_timeouts = set(range(1, 100))
    with pytest.raises(SandboxUnavailable, match="最后一次会话查询未完成"):
        controller.run(timeout=.65)
    assert 1 < controller.connected_checks < 100
    assert not controller.output.exists()
    assert controller.calls[-1] == ("stop", controller.guest_id)


def test_successful_exact_check_releases_measurement_after_throttled_timeout(tmp_path, monkeypatch):
    times = []
    clock = [0.]
    (tmp_path / "measurement.json").write_bytes(b"mock result")
    monkeypatch.setattr(sandbox, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sandbox, "sleep", lambda duration: clock.__setitem__(0, clock[0] + duration))

    def observe(*_):
        times.append(clock[0])
        if len(times) == 1:
            raise sandbox._SessionListTimeout("Windows Sandbox list 超时")
        return {_OTHER_GUEST}

    monkeypatch.setattr(sandbox, "_running", observe)
    sandbox._wait_for_measurement(None, _OTHER_GUEST, Viewer(), tmp_path, 30, BytesIO(), BytesIO())
    assert len(times) == 2 and times[0] >= 5 and times[1] - times[0] >= 5


def test_measurement_wait_is_bounded_even_when_desktop_stays_open(tmp_path, monkeypatch):
    ticks = iter([10.0, 10.5, 11.0])
    monkeypatch.setattr(sandbox, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(sandbox, "sleep", lambda duration: None)
    monkeypatch.setattr(sandbox, "_running", lambda *_: {_OTHER_GUEST})
    with pytest.raises(SandboxUnavailable, match="测量超时"):
        sandbox._wait_for_measurement(None, _OTHER_GUEST, Viewer(), tmp_path, 11.0, BytesIO(), BytesIO())


def test_output_over_size_limit_is_not_published(controller, monkeypatch):
    monkeypatch.setattr(sandbox, "_RESULT_LIMIT", 1)
    with pytest.raises(SandboxUnavailable, match="产物过多"):
        controller.run()
    assert not controller.output.exists() and not controller.active


@pytest.mark.parametrize(("verb", "timeout_error"), [
    ("list", sandbox._SessionListTimeout), ("start", SandboxUnavailable), ("stop", SandboxUnavailable),
])
def test_raw_cli_timeout_kills_only_the_current_cli_process(tmp_path, monkeypatch, verb, timeout_error):
    class Hanging(Viewer):
        def wait(self, *, timeout):
            if not self.finished:
                raise TimeoutExpired("wsb.exe", timeout)
            return 0

    process = Hanging()
    killed, released = [], []
    monkeypatch.setattr(sandbox.processes, "spawn", lambda *_args, **_kwargs: process)

    def kill(candidate):
        killed.append(candidate)
        candidate.finished = True

    monkeypatch.setattr(sandbox.processes, "kill_tree", kill)
    monkeypatch.setattr(sandbox.processes, "release", released.append)
    with pytest.raises(timeout_error, match=f"{verb} 超时") as rejected:
        sandbox._wsb(tmp_path / "wsb.exe", verb, timeout=.2)
    assert type(rejected.value) is timeout_error
    assert killed == released == [process]
