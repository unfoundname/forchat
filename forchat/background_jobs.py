"""Local durable jobs. A completed step, its checkpoint, and results commit together."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4


_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\Z")
_MEDIA_TYPE = re.compile(r"[a-z0-9.+-]+/[a-z0-9.+-]+\Z")
_JSON_LIMIT = 8 * 1024 * 1024
_ARTIFACT_LIMIT = 16 * 1024 * 1024
_MAX_ARTIFACTS = 30
_HEARTBEAT_TIMEOUT = 15


@dataclass(frozen=True)
class JobArtifact:
    name: str
    media_type: str
    content: bytes


@dataclass(frozen=True)
class JobStep:
    checkpoint: dict[str, Any]
    completed: int
    total: int
    message: str
    done: bool = False
    result: dict[str, Any] | None = None
    artifacts: tuple[JobArtifact, ...] = ()


def _json_object(value: dict) -> str:
    if not isinstance(value, dict):
        raise ValueError("background job data must be a JSON object")
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > _JSON_LIMIT:
        raise ValueError("background job data exceeds its storage limit")
    return encoded


def _artifact_rows(artifacts: tuple[JobArtifact, ...]):
    names = set()
    size = 0
    if len(artifacts) > _MAX_ARTIFACTS:
        raise ValueError("too many background job artifacts")
    for artifact in artifacts:
        if not _NAME.fullmatch(artifact.name) or artifact.name in names:
            raise ValueError("invalid or duplicate background job artifact name")
        if not _MEDIA_TYPE.fullmatch(artifact.media_type) or not isinstance(artifact.content, bytes):
            raise ValueError("invalid background job artifact type or content")
        size += len(artifact.content)
        if size > _ARTIFACT_LIMIT:
            raise ValueError("background job artifacts exceed their storage limit")
        names.add(artifact.name)
        yield (artifact.name, artifact.media_type, len(artifact.content),
               hashlib.sha256(artifact.content).hexdigest(), artifact.content)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    request_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    payload TEXT NOT NULL,
    checkpoint TEXT NOT NULL DEFAULT '{}',
    completed INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    owner TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    result TEXT,
    error TEXT,
    UNIQUE (kind, request_id)
);
CREATE INDEX IF NOT EXISTS job_claim_order ON jobs(status, updated_at);
CREATE TABLE IF NOT EXISTS artifacts (
    job_id TEXT NOT NULL REFERENCES jobs(id),
    name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    content BLOB NOT NULL,
    PRIMARY KEY (job_id, name)
);
CREATE TABLE IF NOT EXISTS runner (
    slot INTEGER PRIMARY KEY CHECK (slot = 1),
    owner TEXT NOT NULL,
    pid INTEGER NOT NULL,
    started_at REAL NOT NULL,
    heartbeat_at REAL NOT NULL
);
"""


class BackgroundJobs:
    """Persist one device's jobs independently of any client or foreground session."""

    @staticmethod
    def database_path(profile_root: Path | str) -> Path:
        return Path(profile_root).resolve() / ".background" / "jobs.sqlite3"

    def __init__(self, profile_root: Path | str):
        self.path = self.database_path(profile_root)
        self.root = self.path.parent
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()

    @staticmethod
    def _job(db, job_id: str):
        return db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    @staticmethod
    def _view(db, row):
        if row is None:
            return None
        result = dict(row)
        for internal in ("request_id", "owner", "checkpoint"):
            result.pop(internal)
        for key in ("payload", "result"):
            result[key] = json.loads(result[key]) if result[key] is not None else None
        result["artifacts"] = []
        if row["status"] == "completed":
            result["artifacts"] = [dict(item) for item in db.execute(
                "SELECT name,media_type,size,sha256 FROM artifacts WHERE job_id = ? ORDER BY rowid", (row["id"],)
            )]
        return result

    def submit(self, kind: str, payload: dict, request_id: str | None = None) -> dict:
        if not isinstance(kind, str) or not _NAME.fullmatch(kind):
            raise ValueError("invalid background job kind")
        if request_id is not None and (not isinstance(request_id, str) or not _NAME.fullmatch(request_id)):
            raise ValueError("invalid background job request ID")
        encoded = _json_object(payload)
        with self._write() as db:
            if request_id is not None:
                row = db.execute(
                    "SELECT * FROM jobs WHERE kind = ? AND request_id = ?", (kind, request_id)
                ).fetchone()
                if row is not None:
                    if row["payload"] != encoded:
                        raise ValueError("background job request ID is already bound to different input")
                    return self._view(db, row)
            job_id = f"job-{uuid4().hex}"
            now = time.time()
            db.execute(
                "INSERT INTO jobs (id,kind,request_id,payload,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                (job_id, kind, request_id, encoded, now, now),
            )
            return self._view(db, self._job(db, job_id))

    def list(self, kind: str | None = None, *, limit: int = 100,
             project_id: str | None = None, legacy_repo: str | None = None) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM jobs WHERE (? IS NULL OR kind = ?) AND "
                "(? IS NULL OR json_extract(payload, '$.project_id') = ? OR "
                "(json_type(payload, '$.project_id') IS NULL AND json_extract(payload, '$.repo') = ?)) "
                "ORDER BY created_at DESC,id LIMIT ?",
                (kind, kind, project_id, project_id, legacy_repo, max(1, min(100, limit))),
            ).fetchall()
            return [self._view(db, row) for row in rows]

    def get(self, job_id: str) -> dict | None:
        with closing(self._connect()) as db:
            return self._view(db, self._job(db, job_id))

    def control(self, job_id: str, action: str) -> dict | None:
        transitions = {
            "pause": ("paused", {"queued", "running"}),
            "resume": ("queued", {"paused", "failed"}),
            "stop": ("stopped", {"queued", "running", "paused"}),
        }
        if action not in transitions:
            raise ValueError("unknown background job action")
        target, allowed = transitions[action]
        with self._write() as db:
            row = self._job(db, job_id)
            if row and row["status"] in allowed:
                db.execute("UPDATE jobs SET status = ?, owner = NULL, error = NULL, updated_at = ? WHERE id = ?",
                           (target, time.time(), job_id))
                row = self._job(db, job_id)
            return self._view(db, row)

    def artifact(self, job_id: str, name: str) -> tuple[dict, bytes] | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT name,media_type,size,sha256,content FROM artifacts "
                             "WHERE job_id = ? AND name = ?", (job_id, name)).fetchone()
        if row is None:
            return None
        metadata = dict(row)
        content = metadata.pop("content")
        return metadata, content

    def runner_status(self) -> dict:
        with closing(self._connect()) as db:
            row = db.execute("SELECT pid,started_at,heartbeat_at FROM runner WHERE slot = 1").fetchone()
        if row is None:
            return {"online": False, "pid": None, "started_at": None, "heartbeat_at": None}
        return {**dict(row), "online": 0 <= time.time() - row["heartbeat_at"] < _HEARTBEAT_TIMEOUT}

    def start_runner(self, owner: str, pid: int) -> None:
        """Called with the profile's exclusive OS execution lock held."""
        now = time.time()
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO runner VALUES (1,?,?,?,?)", (owner, pid, now, now))

    def heartbeat(self, owner: str) -> None:
        with self._write() as db:
            db.execute("UPDATE runner SET heartbeat_at = ? WHERE owner = ?", (time.time(), owner))

    def stop_runner(self, owner: str) -> None:
        with self._write() as db:
            db.execute("DELETE FROM runner WHERE owner = ?", (owner,))

    def has_work(self, kind: str) -> bool:
        with closing(self._connect()) as db:
            return db.execute("SELECT 1 FROM jobs WHERE kind = ? AND status IN ('queued','running') LIMIT 1",
                              (kind,)).fetchone() is not None

    def claim_step(self, owner: str, kinds: tuple[str, ...] | None = None) -> dict | None:
        with self._write() as db:
            if not db.execute("SELECT 1 FROM runner WHERE owner = ?", (owner,)).fetchone():
                return None
            query = "SELECT * FROM jobs WHERE status IN ('queued','running') "
            if kinds is not None:
                query += "AND kind IN (" + ",".join("?" for _ in kinds) + ") "
            row = db.execute(query + "ORDER BY updated_at,id LIMIT 1", kinds or ()).fetchone()
            if row is None:
                return None
            attempts = row["attempts"] + int(row["owner"] != owner)
            db.execute("UPDATE jobs SET status = 'running', owner = ?, attempts = ?, updated_at = ? WHERE id = ?",
                       (owner, attempts, time.time(), row["id"]))
            return {"id": row["id"], "kind": row["kind"], "payload": json.loads(row["payload"]),
                    "checkpoint": json.loads(row["checkpoint"])}

    @staticmethod
    def _owns_running(db, row, owner: str) -> bool:
        return bool(row and row["status"] == "running" and row["owner"] == owner
                    and db.execute("SELECT 1 FROM runner WHERE owner = ?", (owner,)).fetchone())

    def commit_step(self, owner: str, job_id: str, step: JobStep) -> bool:
        if (type(step.completed) is not int or type(step.total) is not int
                or not 0 <= step.completed <= step.total):
            raise ValueError("invalid background job progress")
        if not step.done and (step.artifacts or step.result is not None):
            raise ValueError("background job outputs can only be published on completion")
        checkpoint = _json_object(step.checkpoint)
        result = _json_object(step.result) if step.result is not None else None
        artifacts = list(_artifact_rows(step.artifacts))
        with self._write() as db:
            row = self._job(db, job_id)
            if not self._owns_running(db, row, owner):
                return False
            if step.completed < row["completed"]:
                raise ValueError("background job progress cannot go backwards")
            db.execute(
                "UPDATE jobs SET status = ?,checkpoint = ?,completed = ?,total = ?,message = ?,"
                "result = ?,updated_at = ? WHERE id = ?",
                ("completed" if step.done else "running", checkpoint, step.completed, step.total,
                 step.message[:400], result, time.time(), job_id),
            )
            db.executemany("INSERT INTO artifacts VALUES (?,?,?,?,?,?)", [(job_id, *artifact) for artifact in artifacts])
            return True

    def fail_step(self, owner: str, job_id: str, error: str) -> None:
        with self._write() as db:
            if self._owns_running(db, self._job(db, job_id), owner):
                db.execute("UPDATE jobs SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
                           (error[:200], time.time(), job_id))
