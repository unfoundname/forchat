from pathlib import Path

import pytest

from forchat import settings_store
from forchat.app_paths import app_data_dir
from forchat.run_guard import disk_free_mb
from forchat.run_services import default_manager
from forchat.run_snapshot import cli_runs_root
from forchat.trigger_store import TriggerStore


def test_new_app_state_uses_profile_outside_launch_directory(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    profile = tmp_path / "profile"
    monkeypatch.chdir(source)
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(profile))
    monkeypatch.delenv("FORCHAT_TRIGGERS_PATH", raising=False)
    manager = default_manager()
    assert manager.runs_root == cli_runs_root(source) == profile / ".runs"
    assert manager.workflow_registry.installed_root == profile / "workflows"
    assert not profile.exists()
    assert disk_free_mb(manager.runs_root) >= 0
    with pytest.raises(ValueError, match="重叠"):
        cli_runs_root(tmp_path)

    settings_store.SettingsStore().save({"discussion_access_mode": "workspace"})
    assert (profile / "settings.json").is_file()
    store = TriggerStore()
    try:
        assert store.path == profile / ".triggers" / "triggers.db"
        assert store.path.is_file()
    finally:
        store.close()
    assert not list(source.iterdir())


def test_legacy_settings_read_only_until_saved_in_new_profile(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy" / "settings.json"
    legacy.parent.mkdir()
    original = '{"discussion_access_mode":"full"}'
    legacy.write_text(original, encoding="utf-8")
    profile = tmp_path / "profile"
    monkeypatch.delenv("FORCHAT_DATA_DIR", raising=False)
    monkeypatch.setattr(settings_store, "app_data_dir", lambda: profile)
    monkeypatch.setattr(settings_store, "_LEGACY_CONFIG", legacy)
    settings = settings_store.SettingsStore()
    assert settings.default_access_mode == "full"
    assert not profile.exists()
    settings.save({"discussion_access_mode": "workspace"})
    assert settings_store.SettingsStore().default_access_mode == "workspace"
    assert legacy.read_text(encoding="utf-8") == original

    monkeypatch.setenv("FORCHAT_DATA_DIR", str(tmp_path / "independent"))
    assert settings_store.SettingsStore(tmp_path / "independent" / "settings.json").data == {}


def test_app_data_override_must_be_absolute(monkeypatch):
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(Path("relative")))
    with pytest.raises(ValueError, match="绝对路径"):
        app_data_dir()


def test_app_data_override_must_stay_outside_the_source_checkout(monkeypatch):
    checkout = Path(__file__).resolve().parents[1]
    if not (checkout / ".git").exists():
        pytest.skip("source checkout required")
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(checkout / "accidental-profile"))
    with pytest.raises(ValueError, match="源码仓库外"):
        app_data_dir()
