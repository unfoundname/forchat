import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from forchat import installed_checks, windows_process_image


class FakePage:
    def __init__(self, url, calls):
        self.url = url
        self.calls = calls

    def wait_for_url(self, pattern, *, timeout):
        assert pattern.match(self.url)
        self.calls.append("renderer-matched")

    def wait_for_selector(self, selector, *, timeout):
        assert selector == "#root > *"
        self.calls.append("root-present")

    def set_default_timeout(self, timeout):
        assert timeout > 0

    def is_closed(self):
        return False

    def close(self):
        self.calls.append("page-closed")


class FakeBrowser:
    def __init__(self, page, calls, response, redirect=False):
        self.contexts = [SimpleNamespace(pages=[page])]
        self.calls = calls
        self.response = response
        self.redirect = redirect

    def new_browser_cdp_session(self):
        self.calls.append("browser-session")
        return self

    def send(self, method):
        assert method == "SystemInfo.getProcessInfo"
        self.calls.append(method)
        if self.redirect:
            self.contexts[0].pages[0].url = "http://127.0.0.1:5173/"
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def detach(self):
        self.calls.append("session-detached")


@pytest.fixture
def app_transport(tmp_path, monkeypatch):
    installed = tmp_path/"installation"/"installed"
    installed.mkdir(parents=True)
    exe = installed/"App.exe"
    exe.write_bytes(b"synthetic image file, no executable process")
    renderer = installed/"resources"/"app"/"out"/"renderer"/"index.html"
    renderer.parent.mkdir(parents=True)
    renderer.write_text("<main>renderer fixture</main>", encoding="utf-8")
    profile = tmp_path/"profile"
    calls = []

    def setup(response, *, where=None, redirect=False):
        page = FakePage(renderer.as_uri()+"#/settings", calls)
        browser = FakeBrowser(page, calls, response, redirect)

        def spawn(argv, **options):
            assert argv[0] == str(exe)
            assert argv[1] == "--user-data-dir=" + str(profile)
            assert options["cwd"] == exe.parent
            (profile/"DevToolsActivePort").write_text("19333\n", encoding="utf-8")
            return SimpleNamespace(pid=59, poll=lambda: None,
                                   wait=lambda timeout: calls.append("launcher-waited"))

        def connect(url, *, timeout):
            assert url == "http://127.0.0.1:19333"
            calls.append("cdp-connected")
            return browser

        def process_image(pid):
            calls.append(("image-query", pid))
            return str(exe) if where is None else str(where)

        monkeypatch.setattr(installed_checks, "current", lambda: None)
        monkeypatch.setattr(installed_checks.process, "spawn", spawn)
        monkeypatch.setattr(installed_checks, "windows_process_image", process_image)
        playwright = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect))
        monkeypatch.setitem(sys.modules, "playwright.sync_api",
                            SimpleNamespace(sync_playwright=lambda: nullcontext(playwright)))
        return exe, profile, renderer, calls

    return setup


def successful_response():
    return {"processInfo": [{"type": "renderer", "id": 912}, {"type": "browser", "id": 440},
                            {"type": "GPU", "id": 712}]}


def test_installed_callback_correlates_renderer_and_actual_browser_not_launcher(app_transport):
    exe, profile, renderer, calls = app_transport(successful_response())

    def observe(page, pid):
        calls.append(("callback", pid))
        return page.url

    url = installed_checks.with_installed_window(exe, profile, {}, observe, renderer_file=renderer)
    assert url == renderer.as_uri() + "#/settings"
    assert calls == [
        "cdp-connected", "renderer-matched", "root-present", "browser-session",
        "SystemInfo.getProcessInfo", "session-detached", ("image-query", 440), ("callback", 440),
        "page-closed", "launcher-waited",
    ]


@pytest.mark.parametrize(("response", "error"), [
    (RuntimeError("SystemInfo unavailable"), "取得浏览器进程身份"),
    ({"processInfo": "malformed"}, "有效进程列表"),
    ({"processInfo": [{"type": "renderer", "id": 440}]}, "唯一的浏览器进程"),
    ({"processInfo": [{"type": "browser", "id": 440}, {"type": "browser", "id": 441}]}, "唯一的浏览器进程"),
    ({"processInfo": [{"type": "browser", "id": True}]}, "有效浏览器 PID"),
    ({"processInfo": [{"type": "browser", "id": 2**32}]}, "有效浏览器 PID"),
])
def test_no_untrusted_pid_can_enter_ui_callback(app_transport, response, error):
    exe, profile, renderer, calls = app_transport(response)
    with pytest.raises(ValueError, match=error):
        installed_checks.with_installed_window(exe, profile, {}, lambda *_: pytest.fail("unverified identity"),
                                               renderer_file=renderer)
    assert "session-detached" in calls and "launcher-waited" in calls
    assert not any(isinstance(call, tuple) for call in calls)


def test_same_basename_from_another_install_rejected(app_transport, tmp_path):
    different = tmp_path/"another-install"/"App.exe"
    different.parent.mkdir()
    different.write_bytes(b"other candidate")
    exe, profile, renderer, calls = app_transport(successful_response(), where=different)
    with pytest.raises(ValueError, match="可执行文件不一致"):
        installed_checks.with_installed_window(exe, profile, {}, lambda *_: pytest.fail("unrelated install"),
                                               renderer_file=renderer)
    assert ("image-query", 440) in calls and "launcher-waited" in calls


@pytest.mark.parametrize("reason", ["redirect", "missing-image"])
def test_matched_image_and_current_renderer_are_both_required(app_transport, reason):
    exe, profile, renderer, calls = app_transport(
        successful_response(), redirect=reason == "redirect", where="" if reason == "missing-image" else None,
    )
    message = "冻结的渲染入口" if reason == "redirect" else "无法核对"
    with pytest.raises(ValueError, match=message):
        installed_checks.with_installed_window(exe, profile, {}, lambda *_: pytest.fail("unverified renderer"),
                                               renderer_file=renderer)
    assert ("image-query", 440) in calls and "page-closed" in calls and "launcher-waited" in calls


def test_windows_image_lookup_closes_only_its_query_handle(tmp_path, monkeypatch):
    executable = tmp_path/"App.exe"
    calls = []

    def open_process(rights, inherits, pid):
        calls.append(("open", rights, inherits, pid))
        return 12

    def image_name(handle, flags, buffer, size):
        assert handle == 12 and flags == 0 and size._obj.value > len(str(executable))
        buffer.value = str(executable)
        return 1

    monkeypatch.setattr(windows_process_image.sys, "platform", "win32")
    monkeypatch.setattr(windows_process_image, "_kernel32", SimpleNamespace(
        OpenProcess=open_process, QueryFullProcessImageNameW=image_name,
        CloseHandle=lambda handle: calls.append(("close", handle)),
    ), raising=False)
    assert windows_process_image.windows_process_image(440) == str(executable)
    assert windows_process_image.windows_process_image(-1) == ""
    assert calls == [("open", 0x1000, False, 440), ("close", 12)]
