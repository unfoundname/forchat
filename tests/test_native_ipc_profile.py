import pytest

from forchat.native_ipc import validate_native_profile


def profile():
    return {
        "global": "api", "subscribe": "on", "fence": "get", "event_channel": "app:event",
        "calls": [{"method": "get", "channel": "app:get"}],
        "topics": ["app:changed", "app:saved"],
        "invocations": [{"name": "read state", "method": "get", "expect": [{"path": "ok", "equals": True}]}],
    }


def test_native_case_inventory_preserves_each_kind():
    assert validate_native_profile(profile()) == ["route get", "read state", "event app:changed", "event app:saved"]


def test_unregistered_method_in_confirmation_is_rejected():
    spec = profile()
    spec["invocations"][0]["confirm"] = {"method": "erase", "expect": [{"path": "ok", "equals": True}]}
    with pytest.raises(ValueError):
        validate_native_profile(spec)


def test_runtime_version_must_be_exact():
    spec = profile()
    spec["electron_version"] = "^35.0.0"
    with pytest.raises(ValueError):
        validate_native_profile(spec)
