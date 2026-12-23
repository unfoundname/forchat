from importlib import import_module

from PIL import Image


capture = import_module("forchat.tools.window_screenshot")


def test_same_title_cannot_certify_host_or_another_instance(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    exe = str(tmp_path / "release" / "ForChat.exe")
    host = str(tmp_path / "ForChat" / "electron.exe")
    windows = [(1, "ForChat")]
    owners = {1: (120, host), 2: (530, exe), 3: (540, exe)}
    monkeypatch.setattr(capture, "WINDOWS", True)
    monkeypatch.setenv("FORCHAT_DESKTOP_HOST_PID", "120")
    monkeypatch.setattr(capture, "_windows", lambda: windows)
    monkeypatch.setattr(capture, "_window_owner", owners.__getitem__)
    captured = []

    def screenshot(hwnd):
        captured.append(hwnd)
        return True, Image.new("RGB", (10, 10), "white"), None

    monkeypatch.setattr(capture, "_capture", screenshot)
    monkeypatch.setattr(capture, "image_output", lambda _: tmp_path / "result.png")
    assert capture.window_screenshot("forchat").startswith("错误：")
    assert capture.window_screenshot("ForChat", pid=120).startswith("错误：")
    windows.extend([(2, "ForChat"), (3, "ForChat")])
    assert capture.window_screenshot("ForChat", executable=exe).startswith("错误：")
    assert capture.window_screenshot("ForChat", pid=530, executable=host).startswith("错误：")
    assert not captured and not (tmp_path / "result.png").exists()
    result = capture.window_screenshot("ForChat", pid=540, executable=exe)
    assert captured == [3] and f"PID=540 executable={exe}" in result

    windows[:] = [(2, "Test fixture")]
    assert "@@IMAGE:" in capture.window_screenshot("fixture")


def test_foreground_fallback_refuses_unconfirmed_window(monkeypatch):
    class User32:
        def SetForegroundWindow(self, hwnd):
            return 0

        def GetForegroundWindow(self):
            return 72

    monkeypatch.setattr(capture, "_user32", User32(), raising=False)
    monkeypatch.setattr(capture.time, "sleep", lambda _: None)
    assert capture._fallback_grab(46) is None
