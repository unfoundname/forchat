"""Durable trigger inbox backed by SQLite WAL.

This is the control-plane store, not a per-event JSON rewrite. The long-lived
agent can claim events atomically and the HTTP handler can insert without
blocking on a full-file write.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .app_paths import app_data_dir
from .event_schema import SCHEMA_VERSION, normalize_ingest, validate_event
from .trigger_rules import TriggerBackpressure, TriggerRules


def default_path(profile: Path | None = None) -> Path:
    return Path(os.environ.get("FORCHAT_TRIGGERS_PATH") or ((profile or app_data_dir()) / ".triggers" / "triggers.db"))


def _dedupe_key(payload: dict[str, Any]) -> str:
    explicit = str(payload.get("dedupe_key") or "").strip()
    if explicit:
        return explicit
    raw = json.dumps(
        {key: payload.get(key) for key in ("type", "url", "image_url", "selection", "text", "page_url", "page_title")},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _process_exists(pid: int) -> bool:
    if sys.platform == "win32":
        import _winapi
        try:
            handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        except PermissionError:
            return True
        except OSError as exc:
            return exc.winerror != 87  # ERROR_INVALID_PARAMETER for a PID that no longer exists
        try:
            return _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0
        finally:
            _winapi.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class TriggerStore(TriggerRules):
    def __init__(self, path: Path | None = None, *, read_only=False) -> None:
        self.path = Path(path or default_path())
        self._lock = threading.RLock()
        if read_only:
            self._conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            self._conn.row_factory = sqlite3.Row
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._ensure_schema()
            self._migrate_json()

    def _ensure_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                schema_version TEXT NOT NULL,
                plugin_id TEXT NOT NULL,
                source TEXT NOT NULL,
                type TEXT NOT NULL,
                trusted INTEGER NOT NULL,
                auto_execute INTEGER NOT NULL,
                status TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                payload TEXT NOT NULL,
                media TEXT,
                run_id TEXT,
                result TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(plugin_id, dedupe_key)
            );
            CREATE INDEX IF NOT EXISTS idx_events_status_created ON events(status, created_at);
            CREATE TABLE IF NOT EXISTS plugins (
                plugin_id TEXT PRIMARY KEY,
                trusted INTEGER NOT NULL,
                auto_execute INTEGER NOT NULL,
                grants TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS agent (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                processed INTEGER NOT NULL,
                last_event_id TEXT,
                last_result TEXT
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            INSERT OR IGNORE INTO plugins(plugin_id, trusted, auto_execute) VALUES ('browser', 1, 1);
            INSERT OR IGNORE INTO agent(id, name, status, processed, last_event_id, last_result)
            VALUES (1, '小宠物', 'idle', 0, NULL, '');
            """
        )
        with self._transaction():
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(plugins)")}
            if "grants" not in columns:
                self._conn.execute("ALTER TABLE plugins ADD COLUMN grants TEXT NOT NULL DEFAULT '[]'")
            event_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(events)")}
            if "binding" not in event_columns:
                self._conn.execute("ALTER TABLE events ADD COLUMN binding TEXT")
            if "dispatch_pid" not in event_columns:
                self._conn.execute("ALTER TABLE events ADD COLUMN dispatch_pid INTEGER")
            self._ensure_rules()

    def _migrate_json(self) -> None:
        """Import the old JSON store once, if present next to the db."""
        source = self.path.with_suffix(".json")
        if not source.is_file():
            return
        count = self._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        if count:
            return
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for plugin_id, settings in (data.get("plugins") or {}).items():
            self.set_plugin(plugin_id, bool(settings.get("trusted")), bool(settings.get("auto_execute")))
        for event in (data.get("events") or {}).values():
            try:
                self._insert_event(event)
            except (KeyError, ValueError, sqlite3.IntegrityError):
                pass
        agent = data.get("agent") or {}
        self._conn.execute(
            """UPDATE agent SET name=?, status=?, processed=?, last_event_id=?, last_result=? WHERE id=1""",
            (agent.get("name") or "小宠物", agent.get("status") or "idle",
             int(agent.get("processed") or 0), agent.get("last_event_id"), agent.get("last_result") or ""),
        )

    def _insert_event(self, event: dict[str, Any]) -> None:
        validate_event(event)
        self._conn.execute(
            """INSERT INTO events(id, schema_version, plugin_id, source, type, trusted, auto_execute,
               status, dedupe_key, payload, media, run_id, result, created_at, updated_at, binding)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (event["id"], event["schema_version"], event["plugin_id"], event["source"], event["type"],
             int(bool(event.get("trusted"))), int(bool(event.get("auto_execute"))), event["status"],
             event["dedupe_key"], json.dumps(event["payload"], ensure_ascii=False),
             None if event.get("media") is None else json.dumps(event["media"], ensure_ascii=False),
             event.get("run_id"), None if event.get("result") is None else json.dumps(event["result"], ensure_ascii=False),
             float(event["created_at"]), float(event["updated_at"]),
             json.dumps(event["binding"], ensure_ascii=False) if event.get("binding") else None),
        )

    def _row_event(self, row: sqlite3.Row) -> dict[str, Any]:
        event = dict(row)
        event.pop("dispatch_pid", None)
        event["trusted"] = bool(event["trusted"])
        event["auto_execute"] = bool(event["auto_execute"])
        event["payload"] = json.loads(event["payload"])
        event["media"] = json.loads(event["media"]) if event.get("media") else None
        event["result"] = json.loads(event["result"]) if event.get("result") else None
        event["binding"] = json.loads(event["binding"]) if event.get("binding") else None
        return event

    def _event(self, event_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return self._row_event(row) if row else None

    def plugin(self, plugin_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM plugins WHERE plugin_id=?", (plugin_id,)).fetchone()
            if row:
                return {"trusted": bool(row["trusted"]), "auto_execute": bool(row["auto_execute"]),
                        "grants": json.loads(row["grants"] or "[]")}
            return {"trusted": False, "auto_execute": False, "grants": []}

    def set_plugin(self, plugin_id: str, trusted: bool | None = None,
                   auto_execute: bool | None = None,
                   grants: list[str] | None = None) -> dict[str, Any]:
        with self._lock:
            current = self.plugin(plugin_id)
            if trusted is not None:
                current["trusted"] = bool(trusted)
            if auto_execute is not None:
                current["auto_execute"] = bool(auto_execute)
            if grants is not None:
                current["grants"] = sorted(set(str(item) for item in grants))
            self._conn.execute(
                "INSERT INTO plugins(plugin_id, trusted, auto_execute, grants) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(plugin_id) DO UPDATE SET trusted=excluded.trusted, "
                "auto_execute=excluded.auto_execute, grants=excluded.grants",
                (plugin_id, int(current["trusted"]), int(current["auto_execute"]),
                 json.dumps(current["grants"], ensure_ascii=False)),
            )
            return current

    def plugins(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM plugins ORDER BY plugin_id").fetchall()
            return {row["plugin_id"]: {"trusted": bool(row["trusted"]),
                                       "auto_execute": bool(row["auto_execute"]),
                                       "grants": json.loads(row["grants"] or "[]")}
                    for row in rows}

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def ingest(self, plugin_id: str, payload: dict[str, Any], *, binding=None, limit=None) -> tuple[dict[str, Any], bool]:
        payload = normalize_ingest(payload)
        with self._transaction():
            plugin = self.plugin(plugin_id)
            if binding and binding["source"] in ("schedule", "webhook"):
                plugin = {"trusted": True, "auto_execute": True}
            key = _dedupe_key(payload)
            existing = self._conn.execute(
                "SELECT * FROM events WHERE plugin_id=? AND dedupe_key=?", (plugin_id, key)
            ).fetchone()
            if existing:
                return self._row_event(existing), True
            if limit is not None and self.pending_count(plugin_id) >= limit:
                raise TriggerBackpressure(plugin_id, limit)
            event = {
                "schema_version": SCHEMA_VERSION,
                "id": f"evt-{uuid.uuid4().hex[:12]}",
                "plugin_id": plugin_id,
                "source": str(payload.get("source") or plugin_id),
                "type": str(payload.get("type") or "note"),
                "trusted": bool(plugin.get("trusted", False)),
                "auto_execute": bool(plugin.get("auto_execute", False)),
                "status": "queued" if plugin.get("trusted") and plugin.get("auto_execute") else "waiting",
                "dedupe_key": key,
                "payload": payload,
                "media": payload.get("media"),
                "run_id": None,
                "result": None,
                "created_at": time.time(),
                "updated_at": time.time(),
                "binding": binding,
            }
            self._insert_event(event)
            count = self._conn.execute("SELECT COUNT(*) FROM events WHERE binding IS NULL").fetchone()[0]
            if count > 500:
                self._conn.execute(
                    "DELETE FROM events WHERE id IN (SELECT id FROM events WHERE binding IS NULL "
                    "AND status IN ('done','failed') ORDER BY created_at ASC LIMIT 50)"
                )
            return event, False

    def claim_next(self, plugin_id: str | None = None) -> dict[str, Any] | None:
        with self._transaction():
            rows = self._conn.execute("SELECT id FROM events WHERE status='queued' AND (? IS NULL OR plugin_id=?) "
                                      "ORDER BY created_at ASC LIMIT 1", (plugin_id, plugin_id))
            row = rows.fetchone()
            if row is None:
                return None
            self._conn.execute("UPDATE events SET status='processing', updated_at=?, dispatch_pid=? WHERE id=?",
                               (time.time(), os.getpid(), row["id"]))
            return self._event(row["id"])

    def queued_plugins(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT plugin_id FROM events WHERE status='queued' ORDER BY plugin_id"
            ).fetchall()
            return [row["plugin_id"] for row in rows]

    def recover_bound_events(self):
        # Only bound runs have a deterministic dispatch ID and can be reattached safely.
        with self._lock:
            owners = self._conn.execute("SELECT DISTINCT dispatch_pid FROM events WHERE status='processing' "
                                        "AND binding IS NOT NULL AND dispatch_pid IS NOT NULL").fetchall()
            for row in owners:
                owner = row["dispatch_pid"]
                if not _process_exists(owner):
                    self._conn.execute("UPDATE events SET status='queued',dispatch_pid=NULL WHERE status='processing' "
                                       "AND binding IS NOT NULL AND dispatch_pid=?", (owner,))

    def finish(self, event_id: str, status: str, result: Any = None, run_id: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            event = self._event(event_id)
            if event is None:
                return None
            encoded = None if result is None else json.dumps(result, ensure_ascii=False)
            self._conn.execute(
                "UPDATE events SET status=?, result=?, run_id=COALESCE(?, run_id), updated_at=? WHERE id=?",
                (status, encoded, run_id, time.time(), event_id),
            )
            self._conn.execute(
                "UPDATE agent SET status='idle', processed=processed+1, last_event_id=?, last_result=? WHERE id=1",
                (event_id, str(result or "")),
            )
            return self._event(event_id)

    def approve(self, event_id: str) -> dict[str, Any] | None:
        with self._lock:
            event = self._event(event_id)
            if event is None or event.get("status") != "waiting":
                return None
            changed = self._conn.execute("UPDATE events SET status='queued', updated_at=? WHERE id=? AND status='waiting'",
                                         (time.time(), event_id)).rowcount
            return self._event(event_id) if changed else None

    def events(self, limit: int = 50, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [self._row_event(row) for row in rows]

    def pending_count(self, plugin_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM events WHERE plugin_id=? AND status IN ('queued', 'processing')",
                (plugin_id,),
            ).fetchone()
            return int(row[0]) if row else 0

    def agent(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM agent WHERE id=1").fetchone()
            return dict(row) if row else {"name": "小宠物", "status": "idle", "processed": 0}

    def mark_agent(self, status: str, event_id: str | None = None) -> None:
        with self._lock:
            self._conn.execute("UPDATE agent SET status=? WHERE id=1", (status,))
            if event_id:
                self._conn.execute("UPDATE agent SET last_event_id=? WHERE id=1", (event_id,))

    def metrics_text(self) -> str:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS count FROM events GROUP BY status"
            ).fetchall()
            agent = self.agent()
        lines = ["# HELP forchat_trigger_events Events in the trigger inbox.",
                 "# TYPE forchat_trigger_events gauge"]
        for row in rows:
            lines.append(f'forchat_trigger_events{{status="{row["status"]}"}} {row["count"]}')
        lines.append(f'forchat_trigger_agent_processed {agent.get("processed", 0)}')
        return "\n".join(lines) + "\n"

    def close(self) -> None:
        with self._lock:
            self._conn.close()
