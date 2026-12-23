"""A developer may hand off a committed change for independent verification."""
import re
from pathlib import Path
from subprocess import SubprocessError

from ..primitives.git_args import git_arguments
from ..primitives.workspace import worker_root
from .dispatch_paths import registered_slice
from .slice_delivery import delivery_proof


def handoff_proof(runtime, worker, args):
    if "review_commit" in args:
        if problem := check_review_handoff(runtime, worker, args):
            return "", problem
    commit, problem = delivery_proof(runtime, worker)
    return commit, problem or source_commit_problem(runtime, worker, args, commit)


def source_commit_problem(runtime, worker, args, observed):
    if "source_commit" not in args:
        return ""
    supplied = args["source_commit"]
    checkout = (worker.dispatch_preflight or {}).get("slice_checkout")
    if not observed or not checkout or not runtime.worktree_factory:
        return "无法核对 source_commit：缺少宿主登记的本轮 Git 工作树或 HEAD。"
    if supplied == observed:
        return ""
    if isinstance(supplied, str) and re.fullmatch(r"[0-9a-f]{7,64}", supplied) and observed.startswith(supplied):
        factory = runtime.worktree_factory
        try:
            tree = registered_slice(factory, runtime.workspace.root, checkout)
            if factory.revision(tree, supplied) == observed:
                return ""
        except (ValueError, OSError, RuntimeError, SubprocessError):
            pass
    return f"报告 source_commit 与宿主核验的本轮提交 {observed} 不匹配，请使用完整 HEAD。"


def committed_in_delivery(runtime, worker, full):
    calls = set()
    for event in runtime.log.iter_events("tools"):
        if (event.get("worker_id") != worker.id or event.get("delivery",1) != worker.delivery
                or event.get("tool") != "git"):
            continue
        call_id = event.get("tool_call_id")
        if event["type"] == "tool_call":
            args = event.get("arguments")
            try:
                if isinstance(args,dict) and git_arguments(args.get("args"))[:1] == ["commit"]:
                    calls.add(call_id)
            except ValueError:
                continue
        elif event["type"] == "tool_result" and call_id in calls:
            match = re.match(r"^\[[^\]\n]* ([0-9a-f]{7,64})\]",event.get("result",""))
            if match and full.startswith(match[1]):
                return True
    return False


def check_review_handoff(runtime, worker, args):
    commit = args["review_commit"]
    factory = runtime.worktree_factory
    if (not worker.parent_id or args.get("verdict") != "PASS" or args.get("unresolved")
            or worker.checks_passed is False or not worker.written_paths or not factory
            or not isinstance(commit,str) or not re.fullmatch("[0-9a-f]{7,64}",commit)):
        return "待独验交接需要已提交的本轮代码和 Git 提交号。若只差独验，将说明放在 summary；真正未解决的问题留在 unresolved。"
    root = worker_root(worker, runtime.workspace)
    try:
        full = factory.revision(root,commit)
        changed = factory.commit_paths(root,full)
        written = {Path(p).as_posix() for p in worker.written_paths}
        if not (factory.contains(full,"HEAD",root) and written.intersection(changed)
                and committed_in_delivery(runtime, worker, full)):
            raise ValueError("当前候选没有包含本轮改动的指定提交")
    except (ValueError,OSError,RuntimeError,SubprocessError) as exc:
        return f"无法核对待验收提交：{exc}"
    args["review_commit"] = full
    return None
