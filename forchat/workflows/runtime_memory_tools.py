"""Worker-private notes, plans and plan history."""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..primitives.report_read import resolve_report_target
from ..primitives.types import WorkerInstance
from .definition import WorkerTemplate
from .runtime_host import WorkflowHost


class MemoryToolsMixin(WorkflowHost):
    # ------------------------------------------------------------------ 事实库（每个 worker 一份，落盘长期保留）
    def _facts_path(self, owner_id: str) -> Path:
        self.facts_dir.mkdir(parents=True, exist_ok=True)
        return self.facts_dir / f"{owner_id}.json"

    def facts_owner(self, worker: WorkerInstance) -> str:
        return worker.facts_owner or worker.id

    def load_facts(self, owner_id: str) -> dict[str, str]:
        path = self._facts_path(owner_id)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return {str(key): str(value) for key, value in (data or {}).items()}

    def save_fact(self, owner_id: str, name: str, content: str) -> Path:
        facts = self.load_facts(owner_id)
        total = sum(len(item) for item in facts.values()) + len(content)
        if total > 20000:
            raise ValueError(f"事实库总计将到 {total} 字符，超过 20000；先精简已有事实")
        facts[name] = content[:4000]
        path = self._facts_path(owner_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return path

    def _tool_read_state(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        key = args.get("key")
        notes = self.load_notes(worker.id)
        plan = self.load_plan(worker.id)
        if key:
            if str(key) == "plan":
                return json.dumps(plan, ensure_ascii=False)
            return json.dumps(notes.get(str(key)), ensure_ascii=False)
        data = {"worker_id": worker.id, "plan": plan, "notes": notes}
        return json.dumps(data, ensure_ascii=False) + "\n\n" + self._resource_line()

    def _tool_write_note(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        key = str(args.get("key"))
        if not key or key == "None":
            return "错误：write_note 需要 key"
        notes = self.load_notes(worker.id)
        notes[key] = args.get("value")
        self.save_notes(worker.id, notes)
        self.log.append("note_written", worker_id=worker.id, key=key)
        return "已写入（本 worker 私有）"

    def _tool_write_plan(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        steps = args.get("steps") or []
        questions = args.get("open_questions") or []
        if not isinstance(steps, list) or any(not isinstance(s, (str, dict)) for s in steps):
            return "错误：steps 必须是字符串或对象数组"
        if not isinstance(questions, list):
            return "错误：open_questions 必须是数组"
        allowed_steps = {"todo", "doing", "done", "blocked", "cancelled"}
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            status = str(step.get("status") or "todo")
            if status in {"in_progress", "pending"}:
                status = "doing" if status == "in_progress" else "todo"
            if status not in allowed_steps:
                return f"错误：steps[{index}].status={status!r} 不合法；只能是 {sorted(allowed_steps)}"
            if not (step.get("text") or step.get("id")):
                return f"错误：steps[{index}] 需要 text 或 id"
        plan_status = str(args.get("status") or "active")
        if plan_status not in {"active", "done", "blocked", "cancelled"}:
            return "错误：plan status 只能是 active / done / blocked / cancelled"
        current = self.load_plan(worker.id)
        expected = args.get("expected_revision")
        if expected is not None and int(expected) != int(current.get("revision", 0)):
            return f"错误：plan 已被改到 v{current.get('revision', 0)}，你基于 v{expected}；先 read_plan 再改"
        revision = int(current.get("revision", 0)) + 1
        plan = {
            "worker_id": worker.id,
            "revision": revision,
            "goal": str(args.get("goal") or current.get("goal") or ""),
            "status": str(args.get("status") or "active"),
            "steps": steps,
            "open_questions": [str(q) for q in questions],
            "updated_by": worker.id,
            "updated_at": time.time(),
        }
        self.save_plan(worker.id, plan)
        self.append_plan_history(worker.id, plan)
        self.log.append(
            "plan_updated", worker_id=worker.id, revision=revision, steps=len(steps), status=plan["status"]
        )
        return f"plan v{revision} 已保存（本 worker 私有）"

    def _tool_read_plan(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        plan = self.load_plan(worker.id)
        if not plan:
            return "（这个 worker 还没有 plan）"
        return json.dumps(plan, ensure_ascii=False)

    def _tool_read_worker_plan(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        target, problem = resolve_report_target(self.workers, str(args.get("worker_id") or ""))
        if target is None:
            return problem
        plan = self.load_plan(target.id)
        if not plan:
            return f"（worker {target.id} 还没有 plan）"
        return json.dumps(plan, ensure_ascii=False)

    def _tool_read_plan_history(self, worker: WorkerInstance, tpl: WorkerTemplate, args: dict) -> str:
        target, problem = resolve_report_target(self.workers, str(args.get("worker_id") or worker.id))
        if target is None:
            return problem
        history = self.load_plan_history(target.id)
        if not history:
            return f"（worker {target.id} 还没有 plan 历史）"
        lines = []
        for item in history[-20:]:
            steps = item.get("steps") or []
            questions = item.get("open_questions") or []
            lines.append(
                f"v{item.get('revision')} [{item.get('status')}] "
                f"steps={len(steps)} open={len(questions)} "
                f"goal={str(item.get('goal') or '')[:80]}"
            )
        return "\n".join(lines)
