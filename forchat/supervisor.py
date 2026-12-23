"""Keep the local ForChat HTTP server alive across crashes."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from .app_paths import app_data_dir
from .exec import spawn
from .recovery import resume_active


def supervise(port: int = 8126) -> None:
    from .settings_store import SettingsStore

    SettingsStore()
    root = Path(__file__).resolve().parent.parent
    log_path = app_data_dir() / "server-supervisor.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "forchat", "--serve", str(port)]
    while True:
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] starting {command}\n")
            log.flush()
            process = spawn(
                command,
                cwd=root,
                env=os.environ.copy(),
                stdout=None,
                stderr=None,
            )
            code = process.wait()
            log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] exited code={code}; restarting\n")
            log.flush()
            if code not in (0, None):
                try:
                    recent = float(os.environ.get("FORCHAT_AUTO_RESUME_RECENT_SECONDS", "3600"))
                    resumed = resume_active(recent_seconds=recent)
                    log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] resumed {len(resumed)} run(s)\n")
                    log.flush()
                except Exception as exc:  # noqa: BLE001 - supervisor must keep running
                    log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] resume failed: {exc}\n")
                    log.flush()
        time.sleep(2)
