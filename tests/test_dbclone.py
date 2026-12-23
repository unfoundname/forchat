"""Database clone executor self-check."""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import run, tmpdir

from forchat.dbclone import CloneError, PostgresCloner, SQLiteCloner, clone_database


def test_sqlite_clone() -> None:
    base = tmpdir()
    source = base / "source.db"
    target = base / "target.db"
    with sqlite3.connect(source) as conn:
        conn.execute("create table items (id integer primary key, name text)")
        conn.execute("insert into items (name) values ('a'), ('b')")
        conn.commit()
    result = SQLiteCloner().clone(source, target)
    assert result.status == "ready"
    with sqlite3.connect(target) as conn:
        rows = conn.execute("select name from items order by id").fetchall()
    assert rows == [("a",), ("b",)]
    cloned = clone_database("sqlite", str(source), str(base / "second.db"))
    assert cloned.status == "ready"


def test_postgres_without_client_tools() -> None:
    if shutil.which("pg_dump") and shutil.which("psql"):
        return
    try:
        clone_database("postgres", "postgresql://source/db", "postgresql://target/db")
    except CloneError:
        return
    raise AssertionError("missing pg_dump/psql must fail clearly")


def test_postgres_adapter_contract() -> None:
    with patch("forchat.dbclone.shutil.which", return_value="/usr/bin/tool"):
        with patch("forchat.dbclone.subproc.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            result = PostgresCloner().clone("postgresql://source/db",
                                             "postgresql://target/db", schema="public")
    assert result.status == "ready"
    assert result.schema == "public"


def main() -> int:
    return run("DatabaseClone 自检", [
        ("SQLite clone", test_sqlite_clone),
        ("PostgreSQL 缺客户端时明确失败", test_postgres_without_client_tools),
        ("PostgreSQL adapter 契约", test_postgres_adapter_contract),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
