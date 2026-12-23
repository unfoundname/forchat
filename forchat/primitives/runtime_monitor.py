"""Background monitor for stuck workers and low-concurrency tails."""
from __future__ import annotations

import os
import threading
import time


def start_watchdog(runtime) -> threading.Event:
    stop = threading.Event()
    try:
        stuck_seconds = float(os.environ.get("FORCHAT_STUCK_SECONDS", "1800"))
        low_seconds = float(os.environ.get("FORCHAT_LOW_CONCURRENCY_SECONDS", "600"))
        min_active = max(1, int(os.environ.get("FORCHAT_MIN_ACTIVE_WORKERS", "2")))
    except ValueError:
        stuck_seconds, low_seconds, min_active = 1800.0, 600.0, 2
    action = os.environ.get("FORCHAT_STUCK_ACTION", "review")
    low_since = None
    last_low_log = 0.0
    warned_deadline = False
    warned_soft = False

    def watch() -> None:
        nonlocal low_since, last_low_log, warned_deadline, warned_soft
        interval = max(1.0, min(30.0, (stuck_seconds if stuck_seconds > 0 else low_seconds) / 4))
        while not stop.wait(interval):
            now = time.time()
            if stuck_seconds > 0:
                for item in runtime.stuck_workers(stuck_seconds):
                    worker_id = item["worker_id"]
                    if item.get("status") != "running" or worker_id in runtime._stuck_reported:
                        continue
                    runtime._stuck_reported.add(worker_id)
                    runtime._suspect_workers.add(worker_id)
                    runtime.log.append(
                        "stuck_detected", worker_id=worker_id,
                        idle_seconds=item.get("idle_seconds"), action=action,
                    )
                    if action == "stop":
                        runtime.force_stop(worker_id)

            active = sum(
                1 for worker in runtime.workers.values()
                if worker.status in ("running", "queued")
            )
            if active <= min_active:
                if low_since is None:
                    low_since = now
                if now - low_since >= low_seconds and now - last_low_log >= low_seconds:
                    runtime.log.append(
                        "low_concurrency", active=active, min_active=min_active,
                        duration_seconds=round(now - low_since, 1),
                    )
                    last_low_log = now
            else:
                low_since = None

            deadline = getattr(runtime, "run_deadline", None)
            if deadline and not warned_deadline and deadline - now <= 600:
                runtime.log.append("deadline_near", remaining_seconds=round(deadline - now, 1))
                warned_deadline = True

            soft = getattr(runtime, "soft_wall_seconds", None)
            if soft and not warned_soft and runtime.started_at + soft - now <= 300:
                runtime.log.append(
                    "soft_deadline_near",
                    soft_seconds=soft,
                    elapsed=round(now - runtime.started_at, 1),
                )
                warned_soft = True

    threading.Thread(target=watch, name="forchat-watchdog", daemon=True).start()
    return stop
