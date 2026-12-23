"""共享目录任务队列：coordinator 提交，远程 agent 租约执行。

目录结构（放在 run 目录下即可，要求 coordinator 与 agent 能访问同一文件系统）：

    remote/tasks/<task>.json        待租约
    remote/leases/<task>.<agent>.json  已租约（含 token/attempt，mtime = 心跳）
    remote/results/<task>.json      执行结果（先写者赢）
    remote/suspects/<task>.json     心跳超时（只标记，不自动重派）
    remote/dead/<task>.json         超过重试上限的毒任务
    remote/cancels/<task>.cancel    取消标记

正确性约定：

- 租约用同目录 `rename` 原子抢占，并带一次性 token；
- `complete()` 校验 token，租约过期后旧 agent 写结果会被拒绝（fencing）；
- 结果文件先写者赢，重复回传是幂等的；
- `requeue()` 有尝试次数上限，超过就进 dead，不会无限重跑。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import suppress
from hashlib import sha256
from pathlib import Path

from .primitives.store import execution_lock


class RemoteQueue:
    def __init__(self, root: Path | str, max_attempts: int = 3) -> None:
        self.root = Path(root)
        self.max_attempts = max(1, int(max_attempts))
        for name in ("tasks", "leases", "results", "cancels", "suspects", "dead", "locks"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    def task_path(self, task_id: str) -> Path:
        return self.root / "tasks" / f"{task_id}.json"

    def _result_path(self, task_id: str) -> Path:
        return self.root / "results" / f"{task_id}.json"

    def _suspect_path(self, task_id: str) -> Path:
        return self.root / "suspects" / f"{task_id}.json"

    def _clear_suspect(self, task_id: str) -> None:
        with suppress(OSError):
            self._suspect_path(task_id).unlink(missing_ok=True)

    def _write(self, path: Path, data: dict) -> None:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, path)

    @staticmethod
    def _read_lease(path: Path) -> dict | None:
        try:
            wrapper = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return wrapper if isinstance(wrapper, dict) else None

    def _owns_lease(self, path: Path, task_id: str, agent_id: str, token: str) -> bool:
        lease = self._read_lease(path)
        return (lease is not None and lease.get("task_id") == task_id
                and lease.get("agent") == agent_id and lease.get("token") == token)

    def _task_lock(self, task_id: str):
        name = sha256(task_id.encode("utf-8")).hexdigest() + ".lock"
        return execution_lock(self.root / "locks", filename=name, blocking=True)

    def submit(self, task_id: str, payload: dict) -> bool:
        """Publish only the first submission for a task, including after coordinator restart."""
        with self._task_lock(task_id):
            target = self.task_path(task_id)
            if (target.is_file() or any((self.root / "leases").glob(f"{task_id}.*.json"))
                    or self._result_path(task_id).is_file()
                    or self.cancelled(task_id) or self.exhausted(task_id)):
                return False
            self._write(target, payload)
            return True

    def exhausted(self, task_id: str) -> bool:
        return (self.root / "dead" / f"{task_id}.json").is_file()

    def cancel(self, task_id: str) -> None:
        (self.root / "cancels" / f"{task_id}.cancel").touch()

    def cancelled(self, task_id: str) -> bool:
        return (self.root / "cancels" / f"{task_id}.cancel").is_file()

    def lease(self, agent_id: str) -> tuple[str, dict, str] | None:
        """返回 (task_id, payload, token)；token 在 complete 时用于 fencing。"""
        for path in sorted((self.root / "tasks").glob("*.json")):
            task_id = path.stem
            target = self.root / "leases" / f"{task_id}.{agent_id}.json"
            with self._task_lock(task_id):
                if (self._result_path(task_id).is_file()
                        or self.exhausted(task_id) or any((self.root / "leases").glob(f"{task_id}.*.json"))):
                    continue
                try:
                    path.rename(target)  # Keep the claim and wrapping invisible to requeue.
                except OSError:
                    continue
                try:
                    payload = json.loads(target.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    try:
                        os.replace(target, self.task_path(task_id))
                    except OSError:
                        pass
                    return None
                attempt = int(payload.pop("__forchat_attempt", 0)) + 1
                token = uuid.uuid4().hex
                self._write(target, {
                    "task_id": task_id, "agent": agent_id, "token": token,
                    "attempt": attempt, "payload": payload,
                })
                return task_id, payload, token
        return None

    def heartbeat(self, task_id: str, agent_id: str, token: str) -> bool:
        lease_path = self.root / "leases" / f"{task_id}.{agent_id}.json"
        try:
            with self._task_lock(task_id):
                if self._result_path(task_id).is_file() or not self._owns_lease(lease_path, task_id, agent_id, token):
                    return False
                os.utime(lease_path, None)
                self._clear_suspect(task_id)
        except (OSError, RuntimeError):
            return False
        return True

    def complete(self, task_id: str, agent_id: str, token: str, result: dict) -> bool:
        """只有当前租约持有者能写结果；重复回传先写者赢。"""
        lease_path = self.root / "leases" / f"{task_id}.{agent_id}.json"
        with self._task_lock(task_id):
            if not self._owns_lease(lease_path, task_id, agent_id, token):
                return False
            result_path = self._result_path(task_id)
            if not result_path.is_file():
                self._write(result_path, result)
            self._clear_suspect(task_id)
            lease_path.unlink(missing_ok=True)
            return True

    def result(self, task_id: str) -> dict | None:
        path = self._result_path(task_id)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def mark_suspects(self, timeout: float = 1800.0) -> list[str]:
        """心跳超时的租约只标记为 suspect，不自动重派（先让人/父 agent 视察）。"""
        now = time.time()
        marked: list[str] = []
        for lease in list((self.root / "leases").glob("*.json")):
            try:
                if now - lease.stat().st_mtime <= timeout:
                    continue
                wrapper = self._read_lease(lease) or {}
                task_id, agent_id, token = (wrapper.get(key) for key in ("task_id", "agent", "token"))
                if not all(isinstance(item, str) and item for item in (task_id, agent_id, token)):
                    continue
                with self._task_lock(task_id):
                    if self._result_path(task_id).is_file():
                        self._clear_suspect(task_id)
                        continue
                    if (not self._owns_lease(lease, task_id, agent_id, token)
                            or now - lease.stat().st_mtime <= timeout):
                        continue
                    suspect = self._suspect_path(task_id)
                    if suspect.is_file():
                        continue
                    self._write(suspect, {
                        "task_id": task_id, "agent": agent_id, "lease": lease.name, "since": now,
                        "note": "lease heartbeat stale; inspect before requeue/cancel",
                    })
                    marked.append(task_id)
            except (OSError, RuntimeError):
                continue
        return marked

    def suspects(self) -> list[dict]:
        items = []
        for path in sorted((self.root / "suspects").glob("*.json")):
            try:
                items.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        return items

    def dead_tasks(self) -> list[dict]:
        items = []
        for path in sorted((self.root / "dead").glob("*.json")):
            try:
                items.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        return items

    def requeue(self, task_id: str, max_attempts: int | None = None) -> bool:
        """显式重派；超过尝试上限进 dead，绝不无限重跑。"""
        with self._task_lock(task_id):
            if self._result_path(task_id).is_file():
                return False
            leases = list((self.root / "leases").glob(f"{task_id}.*.json"))
            if not leases:
                return False
            try:
                wrapper = json.loads(leases[0].read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return False
            limit = self.max_attempts if max_attempts is None else max(1, int(max_attempts))
            attempt = int(wrapper.get("attempt", 1))
            if attempt >= limit:
                self._write(self.root / "dead" / f"{task_id}.json", {
                    "task_id": task_id, "attempt": attempt,
                    "reason": "max_attempts", "since": time.time(),
                })
                leases[0].unlink(missing_ok=True)
                self._clear_suspect(task_id)
                return False
            payload = wrapper.get("payload") or {}
            payload["__forchat_attempt"] = attempt
            self._write(self.task_path(task_id), payload)
            leases[0].unlink(missing_ok=True)
            self._clear_suspect(task_id)
            return True
