"""原语层的公共类型：worker、预算、报告、状态。

原则：这里只有"结构"，没有"流程"。任何"先做什么后做什么"都属于 workflow 配置或运行时。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .check_receipt import CheckReceipt
    from .unscoped_checks import WorkspaceCheck

Status = Literal["pending", "queued", "running", "done", "failed", "killed", "interrupted"]


@dataclass
class Budget:
    """token / 墙钟 / 成本 三元预算。用完即判废，由运行时强制执行。

    cost 只有配了价目表（pricing.json / FORCHAT_PRICING）才有意义；
    没配时 cost 字段为 None，报告里明确显示"未知"，不假装是 0。
    """

    tokens: int = 0
    wall_seconds: float = 14400.0
    max_cost_usd: float | None = None
    hard_tokens: int = 0             # 硬上限：超了直接停（0 = 关闭；软上限 tokens 只记账）
    spent_tokens: int = 0
    spent_seconds: float = 0.0
    spent_prompt_tokens: int = 0
    spent_completion_tokens: int = 0
    spent_cache_hit_tokens: int = 0
    spent_cache_miss_tokens: int = 0
    spent_cost_usd: float = 0.0
    soft_logged: bool = False        # 超软预算只记一次事件，不中断

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Budget":
        data = data or {}
        known = {"tokens", "wall_seconds", "max_cost_usd", "hard_tokens"}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"budget 里有未知字段：{sorted(unknown)}")
        hard = data.get("hard_tokens", 0)
        if not isinstance(hard, int) or hard < 0:
            raise ValueError("budget.hard_tokens 必须是非负整数（0 = 关闭）")
        return cls(**{k: data[k] for k in known if k in data})

    def charge(
        self,
        tokens: int = 0,
        seconds: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cache_hit_tokens: int = 0,
        cache_miss_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        self.spent_tokens += max(tokens, 0)
        self.spent_seconds += max(seconds, 0.0)
        self.spent_prompt_tokens += max(prompt_tokens, 0)
        self.spent_completion_tokens += max(completion_tokens, 0)
        self.spent_cache_hit_tokens += max(cache_hit_tokens, 0)
        self.spent_cache_miss_tokens += max(cache_miss_tokens, 0)
        self.spent_cost_usd += max(cost_usd, 0.0)

    def exhausted(self) -> bool:
        """软预算是否已超：只用于记账（超了也继续跑），不用于中断。"""
        if self.tokens > 0 and self.spent_tokens >= self.tokens:
            return True
        return self.max_cost_usd is not None and self.spent_cost_usd >= self.max_cost_usd

    def snapshot(self) -> dict[str, Any]:
        return {
            "tokens": [self.spent_tokens, self.tokens],
            "hard_tokens": self.hard_tokens,
            "seconds": [round(self.spent_seconds, 3), self.wall_seconds],
            "cost_usd": [
                round(self.spent_cost_usd, 4),
                self.max_cost_usd,
            ],
            "prompt_tokens": self.spent_prompt_tokens,
            "completion_tokens": self.spent_completion_tokens,
            "cache_hit_tokens": self.spent_cache_hit_tokens,
            "cache_miss_tokens": self.spent_cache_miss_tokens,
        }

    def restore_spend(self, snapshot: dict[str, Any]) -> None:
        for source, target in (("tokens", "spent_tokens"), ("seconds", "spent_seconds"),
                               ("cost_usd", "spent_cost_usd")):
            if snapshot.get(source):
                setattr(self, target, snapshot[source][0] or 0)
        for name in ("prompt_tokens", "completion_tokens", "cache_hit_tokens", "cache_miss_tokens"):
            if name in snapshot:
                setattr(self, f"spent_{name}", snapshot[name])


@dataclass
class Report:
    """一个worker的结构化交付物。字段是固定的，内容自由。"""

    worker_id: str
    status: str
    summary: str
    verdict: str = "PASS"
    artifacts: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    contracts_used: dict[str, int] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    cost_usd: float | None = None
    created_at: float = field(default_factory=time.time)
    check_receipt: dict[str, Any] | None = None

    stage_receipts: dict[str, dict] = field(default_factory=dict)
    case_results: dict[str, dict] = field(default_factory=dict)
    source_commit: str = ""
    review_commit: str = ""
    slice_revision: dict[str, Any] = field(default_factory=dict)
    delivery_commands: list[list[str] | dict] = field(default_factory=list)
    integration_required: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            **({"stage_receipts": self.stage_receipts} if self.stage_receipts else {}),
            **({"case_results": self.case_results} if self.case_results else {}),
            **({"source_commit": self.source_commit} if self.source_commit else {}),
            **({"review_commit": self.review_commit} if self.review_commit else {}),
            **({"slice_revision": self.slice_revision} if self.slice_revision else {}),
            **({"delivery_commands": self.delivery_commands} if self.delivery_commands else {}),
            **({"integration_required": self.integration_required} if self.integration_required else {}),
            "worker_id": self.worker_id,
            "status": self.status,
            "summary": self.summary,
            "verdict": self.verdict,
            "artifacts": self.artifacts,
            "decisions": self.decisions,
            "unresolved": self.unresolved,
            "evidence": self.evidence,
            "contracts_used": self.contracts_used,
            "budget": self.budget,
            "cost_usd": self.cost_usd,
            "created_at": self.created_at,
            **({"check_receipt": self.check_receipt} if self.check_receipt is not None else {}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], worker_id: str) -> "Report":
        fields = {key: value for key, value in data.items() if key in cls.__dataclass_fields__}
        return cls(**{"status": "failed", "summary": "", **fields, "worker_id": worker_id})


@dataclass
class WorkerInstance:
    """一个运行中的执行单元。agent 与它 1:1。主 worker 在结构上没有任何特殊地位。"""

    id: str
    template: str
    task: str
    parent_id: str | None = None
    depth: int = 0
    status: Status = "pending"
    budget: Budget = field(default_factory=Budget)
    report: Report | None = None
    artifacts: list[str] = field(default_factory=list)
    # 授权范围（相对绑定工作区根的目录）。空 = 整个项目根；非空 = 只允许在这些目录内改动
    scope: list[str] = field(default_factory=list)
    retries_used: int = 0
    steps: int = 0
    write_count: int = 0
    written_paths: list[str] = field(default_factory=list)
    report_draft: dict[str, Any] = field(default_factory=dict)
    pending_repair: dict[str, Any] = field(default_factory=dict)
    repair_progress: dict[str, Any] = field(default_factory=dict)
    # 事实归属：restart 复用同一个 worker 的事实；空 = 自己
    facts_owner: str = ""
    # 本轮结束后重置对话（worker 自己调用 restart）
    restart_requested: bool = False
    # 最近一次 run_checks 的结果（None = 没跑过）；require_checks 模板用它做 report 门禁
    checks_passed: bool | None = None
    workspace_check: WorkspaceCheck | None = None
    check_scope: dict[str, Any] | None = None
    check_receipt: CheckReceipt | None = None
    dispatch_preflight: dict[str, Any] | None = None
    # 最近一次 repo_hygiene 的结果（None = 没跑过）；require_hygiene 模板用它做 report 门禁
    hygiene_passed: bool | None = None
    # 追加式快照：已经落盘的消息条数；-1 表示下一次要写 reset
    snapshot_offset: int = 0
    # 模型流式生成耗时（不含等工具/等子 worker），用于算 output tokens/s
    generation_seconds: float = 0.0
    # fork_spawn：父 worker 注入的对话上下文（只读副本）
    inherited_messages: list[dict[str, Any]] = field(default_factory=list)
    delivery: int = 1
    missing_scope_delivery: int = 0
    last_prompt_tokens: int = 0
    # Only the fingerprints of host facts already sent to this conversation.
    context_marks: dict[str, str] = field(default_factory=dict)
    # Surviving exchange numbers at the last cut and the last soft reminder.
    compression: dict[str, Any] = field(default_factory=dict)
    # Published once per conversation. These describe the wire format, not grants.
    published_tools: list[dict] | None = field(default=None, init=False, repr=False, compare=False)
    tools_saved: bool = field(default=False, init=False, repr=False, compare=False)
    acceptance_receipts: dict[str, dict] = field(default_factory=dict)
    workspace_path: str = ""
    worktree_ref: str = ""
    input_seq: int = 0
    last_instruction: str = ""
    # 当前轮尚未记账的时间起点，只在运行中的进程内使用。
    wall_charge_at: float | None = field(default=None, init=False, repr=False, compare=False)

    def restore_published_tools(self, snapshot: dict) -> None:
        # Old journals have only the conversation. Bind the current schema on
        # their first new request, without rewriting the historic transcript.
        if self.published_tools is None and isinstance(snapshot.get("published_tools"), list):
            self.published_tools = snapshot["published_tools"]
            self.tools_saved = True

    def remember_artifact(self, path: str) -> None:
        normalized = path.replace("\\", "/")
        name = normalized.rsplit("/", 1)[-1]
        self.artifacts = [previous for previous in self.artifacts
                          if previous.replace("\\", "/").rsplit("/", 1)[-1] != name]
        self.artifacts.append(normalized)

    def execution_state(self) -> dict[str, Any]:
        return {"budget": dict(vars(self.budget)), **{
            name: getattr(self, name) for name in (
                "task", "scope", "facts_owner", "steps", "write_count", "retries_used",
                "generation_seconds", "inherited_messages", "delivery", "workspace_path", "input_seq",
                "last_instruction", "written_paths", "report_draft", "pending_repair", "repair_progress", "check_scope",
                "dispatch_preflight", "artifacts", "worktree_ref", "missing_scope_delivery", "acceptance_receipts",
                "last_prompt_tokens", "context_marks", "compression",
            )
        }}

    def restore_execution_state(self, state: dict[str, Any]) -> None:
        if isinstance(state.get("budget"), dict):
            self.budget = Budget(**{key: value for key, value in state["budget"].items()
                                    if key in Budget.__dataclass_fields__})
        for name in self.execution_state():
            if name != "budget" and name in state:
                setattr(self, name, state[name])
        if "report_draft" not in state and isinstance(state.get("contract_report_draft"), dict):
            self.report_draft = state["contract_report_draft"]
