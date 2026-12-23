"""Settings files written by Windows tools may contain a UTF-8 BOM."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from forchat.settings_store import SettingsStore


def test_settings_with_bom_are_loaded() -> None:
    from _support import tmpdir

    path = tmpdir() / "settings.json"
    path.write_text('\ufeff' + json.dumps({"DEEPSEEK_API_KEY": "test-key"}), encoding="utf-8")
    store = SettingsStore(path)
    assert store.data.get("DEEPSEEK_API_KEY") == "test-key"


def test_default_access_applies_only_to_new_sessions(tmp_path, monkeypatch) -> None:
    from urllib.error import HTTPError

    from test_workflow_desktop import lab_server, request

    path = tmp_path / "settings.json"
    with lab_server(tmp_path, lambda: None, monkeypatch) as origin:
        assert request(origin, "/settings")["discussion_access_mode"] == "workspace"
        original = request(origin, "/sessions", {})
        request(origin, "/settings", {"discussion_access_mode": "full"})
        assert request(origin, "/sessions", {})["access_mode"] == "full"
        assert request(origin, "/sessions/dot", {})["access_mode"] == "full"
        assert SettingsStore(path).default_access_mode == "full"
        try:
            request(origin, "/settings", {"discussion_access_mode": "invalid"})
        except HTTPError as exc:
            assert exc.code == 400
        else:
            raise AssertionError("invalid default mode was accepted")
        request(origin, "/settings", {"discussion_access_mode": "workspace"})
        assert request(origin, "/sessions/" + original["id"])["access_mode"] == "workspace"
        assert request(origin, "/sessions/dot", {})["access_mode"] == "full"


def test_desktop_runtime_preferences_survive_restart_and_redact_inputs(tmp_path, monkeypatch):
    import os

    from test_desktop_authority import service
    for name in ("FORCHAT_VISION","FORCHAT_MODEL","DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    try:
        with service(tmp_path) as (api,_):
            state=api("/settings",{"DEEPSEEK_API_KEY":"offline-credential-test",
                                   "FORCHAT_MODEL":"saved-model","vision":True})
            assert state["vision"] and state["has_api_key"]
            assert "offline-credential-test" not in str(state)
            api("/settings",{"vision":"false"},expect=400)
        for key in ("FORCHAT_VISION","FORCHAT_MODEL","DEEPSEEK_API_KEY"):
            os.environ.pop(key,None)
        with service(tmp_path) as (api,_):
            state=api("/settings")
            assert state["vision"] and state["model"]=="saved-model"
            assert "offline-credential-test" not in str(state)
    finally:
        for key in ("FORCHAT_VISION","FORCHAT_MODEL","DEEPSEEK_API_KEY"):
            os.environ.pop(key,None)
