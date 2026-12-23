"""Small preflight helper: is the configured chat API usable and funded?"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .settings_store import SettingsStore


def api_balance() -> tuple[bool, str]:
    """Return (ok, human detail). Missing key is allowed for fake/demo providers."""
    settings = SettingsStore()
    key = os.environ.get("DEEPSEEK_API_KEY") or settings.data.get("DEEPSEEK_API_KEY")
    if not key:
        return True, "no api key configured (fake/demo provider)"
    base = (
        os.environ.get("FORCHAT_BASE_URL")
        or settings.data.get("FORCHAT_BASE_URL")
        or "https://api.deepseek.com"
    )
    request = urllib.request.Request(
        base.rstrip("/") + "/user/balance",
        headers={"Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read() or b"{}")
    except (OSError, ValueError) as exc:
        return False, f"balance request failed: {exc}"
    infos = payload.get("balance_infos") or []
    total = ", ".join(
        f"{item.get('currency', '?')} {item.get('total_balance', '?')}"
        for item in infos
    ) or "no balance info"
    return bool(payload.get("is_available")), total


def require_balance() -> None:
    ok, detail = api_balance()
    if not ok:
        raise RuntimeError(f"API 余额不可用（{detail}）；请先充值或更换 DEEPSEEK_API_KEY")


def require_heavy_balance(workflow: str) -> None:
    if workflow == "heavy" and os.environ.get("FORCHAT_PREFLIGHT_BALANCE", "1") != "0":
        require_balance()
