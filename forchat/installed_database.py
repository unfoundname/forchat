"""Read a fresh installed application's SQLite evidence without altering its profile."""
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3

from .atomic_file import read_regular_file
from .check_specs import relative_check_path
from .project_input import ordinary_project_directory, ordinary_project_file


_MAX_DATABASE_BYTES = 64 * 1024 * 1024
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FIELDS = {"after_step", "table", "where", "column", "json_path", "equals"}


def _scalar(value):
    return (value is None or type(value) in (str, int, bool)
            or type(value) is float and math.isfinite(value))


def _identifier(name):
    return isinstance(name, str) and _IDENTIFIER.fullmatch(name) is not None


def _quoted_identifier(name):
    if not _identifier(name):
        raise ValueError("database_check 须使用普通表列名")
    return '"' + name + '"'


def _bindable(value):
    return _scalar(value) and (type(value) is not int or -(2 ** 63) <= value < 2 ** 63)


def fresh_database_plan(plan):
    """Validate a fresh-profile assertion before installing or opening the app."""
    fresh = plan.get("fresh_profile", False)
    if type(fresh) is not bool:
        raise ValueError("fresh_profile 须为布尔值")
    if not fresh:
        if "database_check" in plan:
            raise ValueError("database_check 需要 fresh_profile=true")
        return None
    if plan.get("seed", []) != []:
        raise ValueError("空白配置验收不允许 seed")
    check = plan.get("database_check")
    if not isinstance(check, dict) or set(check) != _FIELDS:
        raise ValueError("database_check 须给出 after_step、table、where、column、json_path 和 equals")
    index = check["after_step"]
    steps = plan["steps"]
    if type(index) is not int or not 1 <= index <= len(steps) or steps[index - 1].get("op") != "click":
        raise ValueError("database_check.after_step 须引用一个实际点击步骤")
    action_visit = steps[index - 1].get("visit", 1)
    if action_visit != 1 or (plan.get("restart") and "visit" in steps[index - 1]):
        raise ValueError("database_check.after_step 引用的点击须在每次启动时执行")
    where = check["where"]
    table = check["table"]
    json_path = check["json_path"]
    if not _identifier(table) or table.lower().startswith("sqlite_") or not _identifier(check["column"]):
        raise ValueError("database_check.table 和 column 须使用普通表名、列名")
    if not isinstance(where, dict) or not where or any(
        not _identifier(key) or not _bindable(value) for key, value in where.items()
    ):
        raise ValueError('database_check.where 须为列名到标量值的非空对象，例如 {"key":"current"}')
    if not isinstance(json_path, list) or any(type(key) is not str or not key for key in json_path):
        raise ValueError('database_check.json_path 须为逐级键名数组，例如 ["settings","enabled"]；整列取 []')
    if not _scalar(check["equals"]):
        raise ValueError("database_check.equals 须为 JSON 标量")
    return check


def fresh_database_assertion(check, steps, visit):
    return {"step": len(steps) + 1, "visit": visit, "label": "SQLite 写入及完整性",
            "expected": {"op": "database", **check}, "status": "unreached"}


def fresh_profile_database(profile, db_relative):
    if not relative_check_path(db_relative):
        raise ValueError("安装数据库须为隔离 profile 内的相对文件")
    relative = Path(db_relative)
    if not relative.parts or profile.resolve() != profile:
        raise ValueError("安装数据库或 profile 路径无效")
    if os.path.lexists(profile) and (
        ordinary_project_directory(profile, Path(".")) is None or any(profile.iterdir())
    ):
        raise ValueError("空白配置验收需要新 profile，已有文件或数据库")
    return relative


def snapshot_profile_database(profile, relative):
    if relative.anchor or not relative.parts or ".." in relative.parts:
        raise ValueError("应用 SQLite 证据须为隔离 profile 内的相对文件")
    target = ordinary_project_file(profile, relative)
    if target is None:
        raise ValueError("安装 SQLite 证据须为隔离 profile 内的普通文件")
    wal = relative.with_name(relative.name + "-wal")
    if os.path.lexists(profile / wal):
        journal = ordinary_project_file(profile, wal)
        if journal is None or journal.stat().st_size != 0:
            raise ValueError("安装 SQLite 尚有未纳入快照的 WAL")
    data = read_regular_file(target, _MAX_DATABASE_BYTES)
    if data is None or not data.startswith(b"SQLite format 3\0"):
        raise ValueError("安装 SQLite 文件不可读、不是 SQLite 或超出验收快照大小")
    return data


def _query_database(db, check, snapshot):
    db.deserialize(snapshot)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    integrity = db.execute("PRAGMA integrity_check(1)").fetchall()
    if integrity != [("ok",)]:
        raise ValueError("应用 SQLite 完整性检查失败")
    status = {"file_exists": True, "integrity": "ok", "sha256": hashlib.sha256(snapshot).hexdigest(), "matched": False}
    table, column, where = check["table"], check["column"], check["where"]
    plain = db.execute("SELECT 1 FROM pragma_table_list(?) WHERE schema='main' AND type='table' AND name=?",
                       (table, table)).fetchone()
    if not plain:
        return {**status, "problem": "数据库没有指定的普通表"}
    fields = {row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}
    if not ({column} | where.keys()) <= fields:
        return {**status, "problem": "数据库没有指定的列"}
    filters = " AND ".join(f'{_quoted_identifier(name)} IS ?' for name in where)
    query = f'SELECT {_quoted_identifier(column)} FROM main.{_quoted_identifier(table)} WHERE {filters} LIMIT 2'
    rows = db.execute(query, tuple(where.values())).fetchall()
    if len(rows) != 1:
        return {**status, "problem": "数据库未找到唯一匹配行", "matching_rows": len(rows)}
    stored = rows[0][0]
    if not isinstance(stored, str):
        return {**status, "problem": "数据库值不是 JSON 文本"}
    try:
        actual = json.loads(stored)
    except (ValueError, RecursionError):
        return {**status, "problem": "数据库值不是有效的 JSON"}
    for key in check["json_path"]:
        if not isinstance(actual, dict) or key not in actual:
            return {**status, "problem": "JSON 值缺少指定字段"}
        actual = actual[key]
    if not _scalar(actual):
        return {**status, "problem": "JSON 字段不是标量"}
    expected = check["equals"]
    return {**status, "actual": actual, "type": type(actual).__name__,
            "matched": type(actual) is type(expected) and actual == expected}


def sample_fresh_database(profile, relative, check):
    if not os.path.lexists(profile / relative):
        return {"file_exists": False, "matched": False, "problem": "应用还没有创建 SQLite 文件"}
    snapshot = snapshot_profile_database(profile, relative)
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            return _query_database(db, check, snapshot)
    except sqlite3.Error as exc:
        raise ValueError("应用 SQLite 文件无法通过只读检查") from exc
