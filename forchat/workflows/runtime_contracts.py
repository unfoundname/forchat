"""ContractMixin：契约写入、读取、变更提案/决策、hash + checks 校验。"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import time
from pathlib import Path

from ..primitives.types import WorkerInstance
from ..primitives.workspace import worker_root
from .definition import WorkerTemplate
from .dispatch_paths import bind_worker_checks
from .runtime_host import WorkflowHost


class ContractMixin(WorkflowHost):

    def _notify_contract_owner(self, sender, target_id, text):
        if not self.wf.workers[self.wf.entry].coordination_only or sender.id == target_id:
            return
        with self._lock:
            recipient = self.workers.get(target_id)
            if recipient and recipient.status == "running" and recipient.report is None:
                self._queue_input(recipient, text, sender=sender.id)

    def _apply_contract(self, worker: WorkerInstance, key: str, content: str,
                        checks: list[dict], status: str, change_reason: str,
                        replace: bool, owner: str | None = None,
                        covers: list[str] | None = None, *, notify_parent=True) -> str:
        contracts = self.state.setdefault("contracts", {})
        existing = contracts.get(key) or {}
        if (existing and existing.get("owner") != worker.id and worker.parent_id
                and self.wf.workers[self.wf.entry].defer_acceptance):
            return f"错误：契约 {key} 由 {existing.get('owner')} 负责，请用 contract 的 propose 提交变更。"
        if existing and not replace:
            return (f"错误：契约 {key} 已存在（v{existing.get('version', 1)}）；"
                    "确实要改请走 propose_contract_change 或 replace=true")
        version = int(existing.get("version", 0)) + 1
        contracts[key] = {
            "content": content,
            "version": version,
            "status": status,
            "owner": owner or worker.id,
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "checks": checks,
            "covers": covers or [],
            "change_reason": change_reason,
            "supersedes": existing.get("version") if existing else None,
        }
        self._save_state()
        self.log.append("contract_written", worker_id=worker.id, key=key,
                        version=version, status=status, replace=bool(existing),
                        checks=len(checks), reason=change_reason[:200])
        if notify_parent and status == "frozen" and worker.parent_id:
            self._notify_contract_owner(worker, worker.parent_id,
                                        f"契约 {key} v{version} 已就绪。可按约定和夹具派出其他需求，无需等实现完工。")
        return (f"契约 {key} v{version} [{status}] 已写入（checks={len(checks)}；"
                "会注入所有 agent 的提示词，compact 也抹不掉）")

    def _tool_write_contract(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        key = str(args.get("key") or "").strip()
        content = str(args.get("content") or "").strip()
        replace = bool(args.get("replace", False))
        checks = args.get("checks") or []
        status = str(args.get("status") or "draft").strip().lower()
        reason = str(args.get("change_reason") or "").strip()
        covers = args.get("covers") or []
        if not key or not content:
            return "错误：write_contract 需要 key 与 content"
        if status not in ("draft", "frozen", "deprecated"):
            return "错误：status 只能是 draft / frozen / deprecated"
        if not isinstance(checks, list) or any(not isinstance(item, dict) for item in checks):
            return "错误：checks 必须是对象数组（格式同 run_checks）"
        if not isinstance(covers, list) or any(not isinstance(item, str) for item in covers):
            return "错误：covers 必须是字符串数组（路由/文件 glob）"
        return self._apply_contract(worker, key, content, checks, status, reason, replace,
                                    covers=[str(c) for c in covers])

    def _tool_read_contracts(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        contracts = self.state.get("contracts") or {}
        key = str(args.get("key") or "").strip()
        if key:
            if key not in contracts:
                return f"错误：找不到契约 {key}"
            contracts = {key: contracts[key]}
        if not contracts:
            return "（还没有契约）"
        lines = [
            f"- {key} v{item.get('version', 1)} [{item.get('status', 'draft')}] "
            f"owner={item.get('owner', '?')} checks={len(item.get('checks') or [])} "
            f"covers={item.get('covers') or []} "
            f"sha={str(item.get('sha256', ''))[:8]}: {item.get('content', '')}"
            for key, item in contracts.items()
        ]
        if key and contracts[key].get("checks"):
            lines.append("验收入口：" + json.dumps(contracts[key]["checks"], ensure_ascii=False))
        pending = [c for c in (self.state.get("contract_changes") or {}).values()
                   if c.get("state") == "pending" and (not key or c.get("key") == key)]
        if pending:
            lines.append("待决策变更：")
            for item in pending:
                lines.append(f"- {item.get('id')} key={item.get('key')} "
                             f"by={item.get('proposed_by')} reason={item.get('reason')}")
        return "\n".join(lines)

    def _tool_propose_contract_change(self, worker: WorkerInstance, tpl: WorkerTemplate,
                                      args: dict) -> str:
        key = str(args.get("key") or "").strip()
        reason = str(args.get("reason") or "").strip()
        content = str(args.get("content") or "").strip()
        checks = args.get("checks") or []
        covers = [str(c) for c in args.get("covers") or []]
        affected = [str(a) for a in args.get("affected") or []]
        status = str(args.get("status") or "frozen").strip().lower()
        if not key or not reason:
            return "错误：propose_contract_change 需要 key 与 reason"
        if not content:
            return "错误：变更请求必须附带完整的新 content（root 批准后直接落盘）"
        if status not in ("draft", "frozen", "deprecated"):
            return "错误：status 只能是 draft / frozen / deprecated"
        if not isinstance(checks, list) or any(not isinstance(item, dict) for item in checks):
            return "错误：checks 必须是对象数组"
        changes = self.state.setdefault("contract_changes", {})
        change_id = f"cc-{len(changes) + 1}"
        changes[change_id] = {
            "id": change_id, "key": key, "reason": reason, "content": content,
            "checks": checks, "covers": covers, "affected": affected,
            "target_status": status,
            "proposed_by": worker.id, "created_at": time.time(), "state": "pending",
        }
        self._save_state()
        self.log.append("contract_change_proposed", worker_id=worker.id,
                        change_id=change_id, key=key, affected=affected,
                        reason=reason[:200])
        self._notify_contract_owner(worker, self._root_id,
                                    f"契约 {key} 有待决变更 {change_id}。{reason}。提案内容为 {content}")
        return (f"变更请求 {change_id} 已提交（key={key}）；"
                "等 root 用 decide_contract_change 决策，批准前不要按新契约实现")

    def _tool_decide_contract_change(self, worker: WorkerInstance, tpl: WorkerTemplate,
                                     args: dict) -> str:
        if worker.parent_id is not None:
            return "错误：只有 root worker 能决定契约变更"
        change_id = str(args.get("change_id") or "").strip()
        approve = bool(args.get("approve", False))
        note = str(args.get("note") or "").strip()
        changes = self.state.get("contract_changes") or {}
        item = changes.get(change_id)
        if item is None:
            return f"错误：没有变更请求 {change_id}"
        if item.get("state") != "pending":
            return f"错误：变更 {change_id} 已经是 {item.get('state')}"
        if approve:
            result = self._apply_contract(
                worker, item["key"], item["content"], item.get("checks") or [],
                item.get("target_status") or "frozen", item.get("reason", ""),
                replace=True, owner=item.get("proposed_by"),
                covers=item.get("covers") or [],
            )
            if not result.startswith("契约"):
                return result
            item["state"] = "approved"
            item["decided_by"] = worker.id
            item["decision_note"] = note
            self.log.append("contract_change_decided", worker_id=worker.id,
                            change_id=change_id, approved=True, key=item["key"])
            self._save_state()
            return f"变更 {change_id} 已批准；{result}"
        item["state"] = "rejected"
        item["decided_by"] = worker.id
        item["decision_note"] = note
        self.log.append("contract_change_decided", worker_id=worker.id,
                        change_id=change_id, approved=False, key=item["key"])
        self._save_state()
        return f"变更 {change_id} 已拒绝" + (f"：{note}" if note else "")

    def _verify_contracts(self, worker: WorkerInstance, tpl: WorkerTemplate,
                          only: str | None = None, *, hash_only: list[str] | None = None) -> str | None:
        """校验契约：内容 hash 未被改写 + 契约里的 checks 全部 PASS。"""
        contracts = self.state.get("contracts") or {}
        targets = {k: v for k, v in contracts.items()
                   if (only is None or k == only) and v.get("status") != "deprecated"}
        if not targets:
            return "错误：没有可校验契约（或指定的 key 不存在/已废弃）"
        runner = self.external.get("run_checks")
        for key, item in targets.items():
            content = str(item.get("content", ""))
            expected = item.get("sha256")
            actual = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if not expected or actual != expected:
                self.contract_violation_count += 1
                self.log.append("contract_violation", worker_id=worker.id, key=key,
                                reason="hash")
                return f"错误：契约 {key} 内容 hash 不匹配（被改写），拒绝"
            checks = item.get("checks") or []
            if not checks:
                if getattr(tpl, "require_contracts", False):
                    self.contract_violation_count += 1
                    self.log.append("contract_violation", worker_id=worker.id, key=key,
                                    reason="no_checks")
                    return f"错误：契约 {key} 没有可执行 checks，无法机器校验"
                if hash_only is not None:
                    hash_only.append(key)
                continue
            if runner is None:
                return "错误：没有可用的 run_checks 执行器，无法校验契约 checks"
            try:
                bound_checks = bind_worker_checks(worker.dispatch_preflight or {}, checks,
                                                  worker_root(worker, self.workspace))
            except (OSError, RuntimeError, ValueError) as exc:
                result = str(exc)
            else:
                payload = json.dumps({"checks": bound_checks}, ensure_ascii=False)
                problem = self.guard("run_checks", payload, worker.scope) if self.guard else None
                result = problem or str(runner[1](payload))
            if not result.startswith("验收总结果：PASS"):
                self.contract_violation_count += 1
                self.log.append("contract_violation", worker_id=worker.id, key=key,
                                reason="checks")
                return f"错误：契约 {key} checks 未通过：{result[:300]}"
            self.log.append("contract_verified", worker_id=worker.id, key=key,
                            version=item.get("version"), checks=len(checks))
        return None

    def _tool_verify_contract(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        only = str(args.get("key") or "").strip() or None
        hash_only: list[str] = []
        problem = self._verify_contracts(worker, tpl, only, hash_only=hash_only)
        if problem:
            return problem
        if hash_only:
            return "契约校验：以下契约仅核对内容哈希，缺少可执行 checks：" + "、".join(hash_only)
        return "契约校验：PASS（hash 与 checks 全部通过）"

    def _coverage_uncovered(self, surface_path: str) -> tuple[list[str], str | None]:
        path = Path(surface_path)
        if not path.is_file():
            return [], f"错误：找不到 {surface_path}。请核对本轮已有清单的路径，或由负责范围定义的 Worker 创建清单后再检查。"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            return [], f"错误：surface 不可读：{exc}"
        raw_items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(raw_items, list) or not raw_items:
            return [], "错误：surface 需要非空 items 数组"
        raw_exceptions = data.get("exceptions", []) if isinstance(data, dict) else []
        if not isinstance(raw_exceptions, list):
            return [], "错误：surface.exceptions 需要数组"
        ids: list[str] = []
        exceptions: list[str] = []
        for field, items, target in (("items", raw_items, ids), ("exceptions", raw_exceptions, exceptions)):
            for index, item in enumerate(items):
                value = item.get("id") if isinstance(item, dict) else item
                if not isinstance(value, str) or not value.strip():
                    return [], f"错误：surface.{field}[{index}] 需要非空字符串 ID"
                target.append(value)
        patterns: list[str] = []
        for item in (self.state.get("contracts") or {}).values():
            if item.get("status") != "deprecated":
                patterns.extend(str(p) for p in item.get("covers") or [])
        uncovered = [
            item_id for item_id in ids
            if item_id not in exceptions
            and not any(fnmatch.fnmatch(item_id, pattern) or item_id == pattern
                        for pattern in patterns)
        ]
        return uncovered, None

    def _coverage_path(self, worker: WorkerInstance | None, surface_path: str | None) -> Path:
        selected = (self.state.get("coverage_surfaces") or {}).get(worker.id) if worker else None
        surface = surface_path or selected or "docs/surface.json"
        if not isinstance(surface, str) or not surface.strip():
            raise ValueError("surface_path 必须是非空字符串")
        root = worker_root(worker, self.workspace)
        path = (root / surface).resolve()
        if worker is not None and not path.is_relative_to(root):
            raise ValueError("surface_path 越界：必须位于当前 worker 工作区内")
        return path

    def _check_coverage(self, surface_path: str | None = None, *,
                        worker: WorkerInstance | None = None) -> str | None:
        try:
            path = self._coverage_path(worker, surface_path)
        except ValueError as exc:
            return f"错误：{exc}"
        uncovered, error = self._coverage_uncovered(str(path))
        if error:
            return error
        if uncovered:
            self.contract_violation_count += 1
            self.log.append("contract_violation", reason="coverage",
                            uncovered=uncovered[:20])
            return ("错误：契约覆盖不足，以下 surface 项没有对应契约（也没有显式豁免）："
                    + "; ".join(uncovered[:10]))
        self.log.append("contract_coverage_checked", surface=str(path), status="PASS")
        return None

    def _tool_check_contract_coverage(self, worker: WorkerInstance, tpl: WorkerTemplate,
                                      args: dict) -> str:
        try:
            surface = str(self._coverage_path(worker, args.get("surface_path")))
        except ValueError as exc:
            return f"错误：{exc}"
        with self._lock:
            self.state.setdefault("coverage_surfaces", {})[worker.id] = surface
            self._save_state()
        problem = self._check_coverage(surface, worker=worker)
        return problem or f"契约覆盖：PASS（{surface} 的条目均有声明或豁免；实现互通须另行联测）"
