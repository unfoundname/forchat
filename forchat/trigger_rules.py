"""Locally authored routes from a source to a fixed action, stored alongside its events."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
from abc import abstractmethod
from contextlib import contextmanager
from typing import Any

_DEFAULTS = {
    "name": "", "source": "browser", "action": "inbox", "workflow": "",
    "instruction": "", "time": "09:00", "weekdays_only": False, "enabled": True,
}


class RuleConflict(ValueError):
    """The route exists but cannot accept this request in its current state."""


class TriggerBackpressure(RuntimeError):
    def __init__(self, plugin_id: str, limit: int) -> None:
        super().__init__(f"plugin {plugin_id} has too many pending events (limit {limit})")
        self.plugin_id = plugin_id
        self.limit = limit


def validate_rule(patch, previous=None, workflow_exists=None):
    unknown = set(patch) - _DEFAULTS.keys()
    if unknown:
        raise ValueError("未知规则字段：" + ", ".join(sorted(unknown)))
    rule = {**_DEFAULTS, **{k: v for k, v in (previous or {}).items() if k in _DEFAULTS}, **patch}
    for key, limit in (("name", 100), ("workflow", 128), ("instruction", 8000)):
        if not isinstance(rule[key], str) or len(rule[key]) > limit:
            raise ValueError(f"{key} 必须是 {limit} 字以内的文本")
        rule[key] = rule[key].strip()
    if not rule["name"]:
        raise ValueError("请填写规则名称")
    if rule["source"] not in ("browser", "webhook", "schedule"):
        raise ValueError("无效的触发来源")
    if previous and previous["source"] != rule["source"]:
        raise ValueError("已创建规则的来源不能更改")
    if rule["action"] not in ("workflow", "inbox", "dot"):
        raise ValueError("无效的执行动作")
    if rule["action"] == "workflow":
        if not re.fullmatch(r"[\w-][\w.-]{0,127}", rule["workflow"]):
            raise ValueError("请选择有效的工作流")
        if workflow_exists and rule["enabled"] and not workflow_exists(rule["workflow"]):
            raise ValueError("所选工作流不可用")
    else:
        rule["workflow"] = ""
    if not isinstance(rule["time"], str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", rule["time"]):
        raise ValueError("时间格式应为 HH:MM")
    if any(type(rule[k]) is not bool for k in ("enabled", "weekdays_only")):
        raise ValueError("启用状态和工作日选项必须为布尔值")
    return rule


def scheduled_slot(rule, reference: float, *, future: bool) -> float:
    """An occurrence in the system's local timezone. A missed series coalesces to the latest."""
    day = dt.datetime.fromtimestamp(reference).date()
    hour = dt.time.fromisoformat(rule["time"])
    step = dt.timedelta(days=1 if future else -1)
    while True:
        slot = dt.datetime.combine(day, hour).timestamp()
        if (not rule["weekdays_only"] or day.weekday() < 5) and ((slot > reference) == future):
            return slot
        day += step


def rule_goal(rule, payload):
    """Keep structured source context intact without leaking transport credentials or binary frames."""
    context = compact_context({k: v for k, v in payload.items()
                               if k not in ("workflow", "instruction", "rule_id", "dedupe_key")})
    description = rule["instruction"] or rule["name"]
    return f"{description}\n\n触发事件输入\n" + json.dumps(context, ensure_ascii=False, indent=2)


def compact_context(value):
    if isinstance(value, dict):
        data = {k: compact_context(v) for k, v in value.items() if k != "frames"}
        if isinstance(value.get("frames"), list):
            data["frame_count"] = len(value["frames"])
        return data
    if isinstance(value, list):
        return [compact_context(item) for item in value]
    if isinstance(value, str) and value.lstrip().lower().startswith("data:"):
        return "[内联附件]"
    return value


def rule_preview(rule, sample=None):
    defaults = {"browser": {"type": "page", "page_title": "当前网页"},
                "webhook": {"type": "message", "text": "一条来自外部应用的消息"},
                "schedule": {"type": "schedule", "time": rule["time"], "weekdays_only": rule["weekdays_only"]}}
    action = {"workflow": f"启动工作流 {rule['workflow']}", "dot": "交给 Dot", "inbox": "存入收件箱"}
    return {"summary": f"收到一次事件后将{action[rule['action']]}。试运行不会实际派发。",
            "goal": rule_goal(rule, sample or defaults[rule["source"]])}


class TriggerRules:
    """Rule operations on the TriggerStore connection. Due-time advancement and enqueue commit together."""
    _conn: sqlite3.Connection
    _lock: threading.RLock

    @abstractmethod
    def ingest(self, plugin_id: str, payload: dict[str, Any], *, binding=None, limit=None) -> tuple[dict, bool]: ...

    def _ensure_rules(self):
        self._conn.execute("""CREATE TABLE IF NOT EXISTS trigger_rules (
            id TEXT PRIMARY KEY, config TEXT NOT NULL, updated_at REAL NOT NULL,
            next_at REAL, hook_key TEXT NOT NULL DEFAULT '')""")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_rules_due ON trigger_rules(next_at)")
        browser_dot = {**_DEFAULTS, "name": "交给 Dot", "action": "dot", "source": "browser",
                       "instruction": "根据我的备注整理当前内容，保留来源和播放位置。"}
        self._conn.execute("INSERT OR IGNORE INTO trigger_rules(id,config,updated_at) VALUES(?,?,?)",
                           ("browser-dot", json.dumps(browser_dot, ensure_ascii=False), time.time()))

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    @staticmethod
    def _public_rule(row):
        return {**json.loads(row["config"]), "id": row["id"], "updated_at": row["updated_at"], "next_at": row["next_at"]}

    def rules(self):
        with self._lock:
            return [self._public_rule(r) for r in self._conn.execute("SELECT * FROM trigger_rules ORDER BY updated_at DESC, id")]

    def _rule_row(self, rule_id):
        row = self._conn.execute("SELECT * FROM trigger_rules WHERE id=?", (rule_id,)).fetchone()
        if not row:
            raise KeyError("未找到这条规则")
        return row

    def rule(self, rule_id):
        with self._lock:
            return self._public_rule(self._rule_row(rule_id))

    def save_rule(self, patch, rule_id=None, workflow_exists=None):
        with self._transaction():
            previous = self.rule(rule_id) if rule_id is not None else None
            rule = validate_rule(patch, previous, workflow_exists)
            rule_id = rule_id or "rule-" + uuid.uuid4().hex[:16]
            now = time.time()
            due = None
            if rule["source"] == "schedule" and rule["enabled"]:
                timer_changed = not previous or any(previous[k] != rule[k] for k in ("enabled", "time", "weekdays_only"))
                due = scheduled_slot(rule, now, future=True) if previous is None or timer_changed else previous["next_at"]
            key = secrets.token_urlsafe(32) if not previous and rule["source"] == "webhook" else ""
            self._conn.execute("""INSERT INTO trigger_rules(id, config, updated_at, next_at, hook_key) VALUES(?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at, next_at=excluded.next_at""",
                               (rule_id, json.dumps(rule, ensure_ascii=False), now, due, key))
            return self.rule(rule_id)

    def hook_key(self, rule_id):
        with self._lock:
            row = self._rule_row(rule_id)
            if not row["hook_key"]:
                raise ValueError("仅 Webhook 规则有接入密钥")
            return row["hook_key"]

    def bind_event(self, rule_id, source, payload, hook_key="", limit=None):
        with self._transaction():
            row = self._rule_row(rule_id)
            rule = self._public_rule(row)
            if rule["source"] != source or source not in ("browser", "webhook"):
                raise ValueError("规则与事件来源不匹配")
            if source == "webhook" and not hmac.compare_digest(row["hook_key"].encode(), hook_key.encode()):
                raise PermissionError("Webhook 密钥无效")
            if not rule["enabled"]:
                raise RuleConflict("这条规则已暂停")
            plugin_id = "browser" if source == "browser" else f"hook:{rule_id}"
            return self._insert_bound_event(rule, plugin_id, payload, limit)

    def _insert_bound_event(self, rule, plugin_id, payload, limit=None):
        # Choose the action solely from the stored local binding, never from sender-supplied fields.
        data = {k: v for k, v in payload.items() if k not in ("workflow", "instruction", "rule_id", "rule_name", "binding")}
        key = data.get("dedupe_key") or json.dumps(data, sort_keys=True, ensure_ascii=False)
        data["dedupe_key"] = rule["id"] + ":" + hashlib.sha256(str(key).encode()).hexdigest()
        binding = {k: rule[k] for k in ("id", "name", "source", "action", "workflow", "instruction")}
        return self.ingest(plugin_id, data, binding=binding, limit=limit)

    def enqueue_due(self, now=None):
        now = time.time() if now is None else now
        with self._lock:
            if not self._conn.execute("SELECT 1 FROM trigger_rules WHERE next_at<=? LIMIT 1", (now,)).fetchone():
                return []
        events = []
        with self._transaction():
            for row in self._conn.execute("SELECT * FROM trigger_rules WHERE next_at<=? ORDER BY next_at,id", (now,)).fetchall():
                rule = self._public_rule(row)
                slot = scheduled_slot(rule, now, future=False)
                payload = {"type": "schedule", "source": "schedule", "scheduled_at": slot,
                           "local_time": dt.datetime.fromtimestamp(slot).astimezone().isoformat(), "dedupe_key": str(slot)}
                event, duplicate = self._insert_bound_event(rule, "timer:" + rule["id"], payload)
                if not duplicate:
                    events.append(event)
                self._conn.execute("UPDATE trigger_rules SET next_at=? WHERE id=?",
                                   (scheduled_slot(rule, now, future=True), rule["id"]))
        return events
