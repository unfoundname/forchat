"""run_checks：跑一组确定性验收脚本，输出 PASS/FAIL。

把"做得好不好"变成机器可判的退出码，而不是信模型在 report 里自述。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from ..check_evidence import candidate_fingerprints, check_baseline, check_evidence_line
from ..check_specs import DEFAULT_CHECK_TIMEOUT, NODE_CHECK_HINT, unavailable_files
from ..checks import run_python_checks
from ..command_result import record_check_observations
from ..isolation import ProjectIsolation, current, workspace
from ..registry import tool
from ..secrets_runtime import redact_secrets
from ..text import clip_text
from ._command_witness import first_command_diagnostic

MAX_OUTPUT = 6000


def _scoped_diagnostic(line, location, root, candidates):
    path = location["path"].replace("\\", "/")
    project = root.resolve().as_posix().rstrip("/") + "/"
    comparable, prefix = (path.casefold(), project.casefold()) if os.name == "nt" else (path, project)
    if comparable.startswith(prefix) and ".." not in Path(path[len(project):]).parts:
        return path[len(project):] + line[location.end("path"):]
    # The tool's private projection drive may already have been released.
    # Only shorten its reported path when it exactly names a scoped candidate.
    if (isinstance(current(), ProjectIsolation) and path[1:3] == ":/"
            and path[3:] in candidates):
        return path[3:] + line[location.end("path"):]
    return line


@tool(
    description="执行项目内已有的 Python 或 Node 测试，按退出码返回 PASS/FAIL 汇总。"
                "用来把验收标准变成机器可判的检查，而不是靠 report 自述。",
    params={
        "checks": "数组：[{name, script, args?, cwd?, parallel?, timeout_seconds?}]。相邻且标 parallel=true 的独立检查并发执行。" + NODE_CHECK_HINT,
        "timeout_seconds": "每项超时秒数，默认 600",
        "baseline_files": "可选：参与比对的冻结参考/数据文件，工作区相对路径；仅声明基准，不包含要修改的候选文件",
        "candidate_files": "可选：本次实际检查的候选文件，工作区相对路径。运行时绑定这些文件的哈希，文件换版后须重新检查。",
    },
)
def run_checks(checks: list[dict], timeout_seconds: float = DEFAULT_CHECK_TIMEOUT,
               baseline_files: list[str] | None = None, candidate_files: list[str] | None = None) -> str:
    if isinstance(checks, str):
        try:
            checks = json.loads(checks)
        except json.JSONDecodeError:
            return "错误：checks 必须是数组或 JSON 数组字符串"
    if isinstance(checks, dict):
        checks = [checks]
    if not isinstance(checks, list) or not checks:
        return "错误：checks 必须是非空数组：[{name, script, cwd?}]"
    references = [] if baseline_files is None else baseline_files
    candidates = [] if candidate_files is None else candidate_files
    for label, values in (("baseline_files", references), ("candidate_files", candidates)):
        if not isinstance(values, list) or any(not isinstance(path, str) or not path.strip() for path in values):
            return f"错误：{label} 必须是文件路径数组"
    root = workspace()
    candidate = candidate_fingerprints(root, candidates)
    if candidates and candidate is None:
        return "错误：候选文件缺失、越界或不可读" + unavailable_files(root, candidates)
    baseline = check_baseline(root, checks, references, timeout_seconds)
    if references and not baseline:
        scripts = [c["script"] for c in checks if isinstance(c,dict) and isinstance(c.get("script"),str)]
        return "错误：基准文件或检查脚本缺失、越界或不可读" + unavailable_files(root, [*references,*scripts])
    outcome = run_python_checks(checks, root, timeout_seconds)
    record_check_observations(outcome["checks"], checks)
    if candidates and candidate != (after := candidate_fingerprints(root, candidates)):
        # A single missing file invalidates the whole fingerprint set. Diagnose
        # individual inputs only on that failure path, never issue a partial receipt.
        if after is None:
            after = {}
            for path in candidate:
                after.update(candidate_fingerprints(root, [path]) or {})
        changed = [path for path, digest in candidate.items() if after.get(path) != digest]
        detail = redact_secrets(json.dumps(changed[:16], ensure_ascii=False))[:1400]
        return ("验收总结果：FAIL\n候选文件在检查期间发生变化，请对最终版本重新检查。"
                f"变更或不可读的文件（共 {len(changed)} 项）：{detail}。检查脚本应只读核验候选，把新记录写到独立位置。")
    if baseline and baseline != check_baseline(root, checks, references, timeout_seconds):
        return "验收总结果：FAIL\n检查脚本或基准文件在检查期间发生变化，请在基准稳定后重新检查。"
    headline = f"验收总结果：{outcome['status'].upper()}"
    fault_hint = ""
    results: list[str] = []
    if baseline:
        if evidence := check_evidence_line(baseline, outcome, candidate):
            results.append(evidence)
    logs: list[str] = []
    for row in outcome["checks"]:
        if row["error"]:
            status = f"FAIL（{row['error']}）"
        else:
            status = "PASS" if row["status"] == "pass" else f"FAIL(exit={row['returncode']})"
            if row["status"] != "pass":
                first, location = first_command_diagnostic(row["stdout"], row["stderr"])
                if first:
                    if location:
                        first = _scoped_diagnostic(first, location, root, candidate or {})
                    diagnostic = redact_secrets(first)[:240]
                    status += " · " + diagnostic
                    if location and not fault_hint:
                        fault_hint = f" · exit={row['returncode']} · {diagnostic}"
        results.append(f"- {row['name']}: {status}")
        parts = []
        if row["stdout"]:
            parts.append(clip_text(row["stdout"], MAX_OUTPUT, "检查输出"))
        if row["stderr"]:
            parts.append("stderr:\n" + clip_text(row["stderr"], MAX_OUTPUT, "检查错误输出"))
        if parts:
            logs.append(f"[{row['name']}]\n" + "\n".join(parts).rstrip())
    # The proof parser expects the evidence on line two. A compact fault on line
    # one remains visible even when the journal omits a large file inventory.
    return "\n".join([headline + fault_hint, *results, *logs])
