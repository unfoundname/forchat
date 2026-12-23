"""Database clone executors for isolated test environments.

SQLite is the verifiable local backend. PostgreSQL is an optional command-line
adapter; it never logs DSNs or passwords.
"""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from forchat import subproc

from .primitives import DatabaseClone


class CloneError(RuntimeError):
    pass


@dataclass
class SQLiteCloner:
    def clone(self, source: Path | str, target: Path | str) -> DatabaseClone:
        source_path = Path(source)
        target_path = Path(target)
        if not source_path.is_file():
            raise CloneError(f"source database not found: {source_path}")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with sqlite3.connect(source_path) as src, sqlite3.connect(target_path) as dst:
                src.backup(dst)
        except sqlite3.Error as exc:
            raise CloneError(f"sqlite clone failed: {exc}") from exc
        return DatabaseClone(source_ref=str(source_path), target_ref=str(target_path),
                             status="ready")


@dataclass
class PostgresCloner:
    """Optional PostgreSQL adapter using pg_dump and psql.

    DSNs are passed to local clients; they are not included in the returned
    contract or error messages.
    """

    pg_dump: str = "pg_dump"
    psql: str = "psql"

    def clone(self, source_dsn: str, target_dsn: str, schema: str = "") -> DatabaseClone:
        if not shutil.which(self.pg_dump) or not shutil.which(self.psql):
            raise CloneError("pg_dump/psql not available")
        with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as handle:
            dump_path = Path(handle.name)
        try:
            dumped = subproc.run(
                [self.pg_dump, "--no-owner", "--no-privileges", "--file", str(dump_path), source_dsn],
                cwd=Path.cwd(), timeout=600,
            )
            if dumped.returncode != 0:
                raise CloneError("pg_dump failed")
            restored = subproc.run(
                [self.psql, "--set", "ON_ERROR_STOP=1", "--file", str(dump_path), target_dsn],
                cwd=Path.cwd(), timeout=600,
            )
            if restored.returncode != 0:
                raise CloneError("psql restore failed")
        finally:
            dump_path.unlink(missing_ok=True)
        return DatabaseClone(source_ref="postgres", target_ref="postgres",
                             schema=schema, status="ready")


def clone_database(
    kind: Literal["sqlite", "postgres"],
    source: str,
    target: str,
    schema: str = "",
) -> DatabaseClone:
    if kind == "sqlite":
        return SQLiteCloner().clone(source, target)
    if kind == "postgres":
        return PostgresCloner().clone(source, target, schema)
    raise CloneError(f"unsupported clone kind: {kind}")
