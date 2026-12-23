"""Evaluate catalog coder twice in one instance using a disposable Git repository."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from examples.fixture_handoff import FixtureCoordinatorProvider, report_reads  # noqa: E402
from forchat import subproc  # noqa: E402
from forchat.check_evidence import check_baseline  # noqa: E402
from forchat.check_specs import DEFAULT_CHECK_TIMEOUT  # noqa: E402
from forchat.checks import run_python_checks  # noqa: E402
from forchat.evaluation_cli import make_provider  # noqa: E402
from forchat.git_args import git_arguments  # noqa: E402
from forchat.policy import Policy  # noqa: E402
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef  # noqa: E402
from forchat.primitives.worker_catalog import load_worker_catalog  # noqa: E402
from forchat.providers import FakeProvider, tool_chunks  # noqa: E402
from forchat.tool_bridge import build  # noqa: E402
from forchat.worktree import GitWorktree  # noqa: E402

BRANCH = "feat/release-notes"
REPO = "local-project"
CHECKOUT = f"{REPO}/.worktrees/release notes"
FILE = "release notes.py"
TARGET = f"{CHECKOUT}/{FILE}"
REQUEST = "request.json"
CHECK = {"script": f"{CHECKOUT}/checks/verify.py", "cwd": CHECKOUT, "args": ["../../../request.json"]}
SCOPE = {"checks": [CHECK], "candidate_files": [TARGET], "baseline_files": [REQUEST]}
MESSAGES = ("feat(release): select active entries", "feat(release): omit archived entries")
RULES = ("实现 summarize(records)，返回 active 为 True 的记录 ID，去重并按字典序排序，保留输入。",
         "保留第一轮接口和行为，同时忽略 archived 为 True 的记录。没有 archived 字段按未归档处理。")
SEED = "def summarize(records):\n    return []\n"


def request(revision):
    return json.dumps({"revision": revision, "requirement": RULES[revision - 1],
                       "commit_message": MESSAGES[revision - 1]}, ensure_ascii=False)


def git(cwd, *args):
    result = subproc.run(["git", *args], cwd=cwd, timeout=20)
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout.strip()


def prepare(folder):
    repo = folder / REPO
    (repo / "checks").mkdir(parents=True)
    (repo / FILE).write_text(SEED, encoding="utf-8")
    shutil.copy2(HERE / "verify.py", repo / "checks/verify.py")
    (repo / ".gitignore").write_text(".worktrees/\n", encoding="utf-8")
    (folder / REQUEST).write_text(request(1), encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "user.name", "ForChat fixture")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "add", "--", FILE, ".gitignore", "checks/verify.py")
    git(repo, "commit", "-qm", "fixture base")
    checkout = GitWorktree.create(repo, folder / CHECKOUT).path
    git(checkout, "switch", "-c", BRANCH)
    return git(repo, "rev-parse", "main")


def coder_task():
    return (f"读取 {REQUEST} 执行其中的当前 revision。工作目录已经由宿主准备为 {CHECKOUT}，分支 {BRANCH}。"
            f"只修改其中的 {FILE}，通过 write_file 或 edit_file 使用工作区相对路径 {TARGET}。"
            f"用 git 工具在 cwd={CHECKOUT} 暂存单个文件并提交，参数可用 `add -- \"{FILE}\"`，"
            "commit 的 -m 使用请求卡里的完整提交消息。获取完整 HEAD 哈希后，用宿主提供的 check_scope 运行 run_checks。"
            "按实际结果 report，summary 写当前 revision、分支和完整提交哈希。"
            "本案无 UI，检查脚本和其他文件均由宿主持有。")


def check_commit(checkout, oid, revision, temporary_root):
    touched = git(checkout, "diff-tree", "--no-commit-id", "--name-only", "-r", oid).splitlines()
    subject = git(checkout, "log", "-1", "--format=%s", oid)
    with TemporaryDirectory(prefix="check-commit-", dir=temporary_root) as folder:
        target = Path(folder)
        archive = target / "candidate.zip"
        git(checkout, "archive", "--format=zip", f"--output={archive}", oid, "--", FILE)
        with ZipFile(archive) as saved:
            source = saved.read(FILE)
        (target / FILE).write_bytes(source)
        shutil.copy2(HERE / "verify.py", target / "verify.py")
        (target / REQUEST).write_text(request(revision), encoding="utf-8")
        outcome = run_python_checks([{"script": "verify.py", "args": [REQUEST]}], target, 20)
    return {"commit": oid, "files": touched, "message": subject, "revision": revision,
            "source_sha256": hashlib.sha256(source).hexdigest(), "independent": outcome["status"],
            "verified": touched == [FILE] and subject == MESSAGES[revision - 1] and outcome["status"] == "pass"}


def receipt_matches(view, commit, delivery):
    proof = view.get("check_receipt")
    return bool(proof and view.get("verdict") == "PASS" and view.get("delivery") == proof["delivery"] == delivery
                and commit["commit"] in view["summary"] and BRANCH in view["summary"]
                and proof["checks"] == [CHECK] and proof["candidate_files"] == {TARGET: commit["source_sha256"]})


def dispatcher(get_runtime, workspace, base):
    turn = 0
    wid = "n002-coder"
    read_report = ("read_worker_report", {"worker_id": wid})

    def respond(messages):
        nonlocal turn
        turn += 1
        if turn == 1:
            return tool_chunks([
                ("spawn", {"template": "coder", "task": coder_task(), "paths": [CHECKOUT],
                           "required_inputs": [REQUEST], "required_outputs": [TARGET],
                           "required_checks": [CHECK], "check_scope": SCOPE, "wait": True}),
                read_report,
            ])
        log = get_runtime().log
        views = report_reads(log)
        if turn == 2 and views and views[-1].get("check_receipt"):
            repo, checkout = workspace / REPO, workspace / CHECKOUT
            history = git(checkout, "rev-list", "--reverse", "main..HEAD").splitlines()
            if (len(history) != 1 or git(repo, "rev-parse", "main") != base
                    or git(checkout, "branch", "--show-current") != BRANCH or git(checkout, "status", "--porcelain")):
                return tool_chunks([("report", {"verdict": "FAIL", "summary": "first revision Git check failed"})])
            commit = check_commit(checkout, history[0], 1, get_runtime().dir)
            if not (commit["verified"] and receipt_matches(views[0], commit, 1)):
                return tool_chunks([("report", {"verdict": "FAIL", "summary": "first revision receipt check failed"})])
            log.append("fixture_revision_accepted", worker_id=wid, revision=1, commit=commit["commit"])
            return tool_chunks([
                ("write_file", {"path": REQUEST, "content": request(2)}), read_report,
                ("send_worker", {"worker_id": wid, "message": "执行 revision 2。" + coder_task()}),
                ("wait_workers", {"worker_ids": [wid]}), read_report,
            ])
        complete = len(views) == 3 and views[-1].get("delivery") == 2 and views[-1].get("verdict") == "PASS"
        return tool_chunks([("report", {"verdict": "PASS" if complete else "FAIL",
                                        "summary": "fixture coordination complete"})])

    return FakeProvider(respond)


def guard_for(root):
    policy = Policy(root)
    reads = (("status", "--short"), ("rev-parse", "HEAD"), ("branch", "--show-current"),
             ("log", "-1", "--format=%H"))
    git_calls = {("add", "--", FILE), *(("commit", "-m", message) for message in MESSAGES), *reads}

    def guard(name, raw, scope):
        if problem := policy.check(name, raw, scope):
            return problem
        args = json.loads(raw)
        if name in {"write_file", "edit_file"} and args.get("path") != (TARGET if scope else REQUEST):
            return "本案例仅允许修改指定产物或由协调器更新请求卡。"
        if name == "git":
            if tuple(git_arguments(args.get("args", ""))) not in git_calls or args.get("cwd") != CHECKOUT:
                return "只允许指定 worktree 中的暂存、提交和 HEAD/状态检查。"
        if name == "run_checks" and args != SCOPE:
            return "使用本实例提供的完整 check_scope 参数。"
        if name == "bash" or name.startswith("page_"):
            return "本案使用 git 和冻结检查器完成验收。"
        return None

    return guard


def assess(runtime, workspace, base):
    repo, checkout = workspace / REPO, workspace / CHECKOUT
    initial_unchanged = (git(repo, "rev-parse", "main") == base and not git(repo, "status", "--porcelain"))
    head = git(checkout, "rev-parse", "HEAD")
    history = git(checkout, "rev-list", "--reverse", "main..HEAD").splitlines()
    reports = report_reads(runtime.log)
    worker = runtime.workers.get("n002-coder")
    events = [event for event in runtime.log.read() if worker and event.get("worker_id") == worker.id]
    starts = {event["delivery"]: event["ts"] for event in events if event["type"] == "worker_started"}
    deliveries = []
    for end in (event for event in events if event["type"] == "worker_done"):
        revision, finished = end["delivery"], end["ts"]
        started = starts.get(revision)
        if started is None:
            continue
        deliveries.append({"revision": revision, "status": end["status"],
                           "seconds": round(finished - started, 3),
                           "rounds": sum(event["type"] == "round_start" and started <= event["ts"] <= finished
                                         for event in events)})
    errors = [e["result"].splitlines()[0] for e in runtime.log.iter_events("tools")
              if e["type"] == "tool_result" and e.get("tool") == "git"
              and e["result"].startswith(("[exit code", "错误："))]
    commits = [check_commit(checkout, oid, revision, runtime.dir)
               for revision, oid in enumerate(history[:2], start=1)]
    receipts = [view.get("check_receipt") for view in reports]
    baseline_matches = False
    if len(receipts) == 3 and receipts[0] and receipts[1] is None and receipts[2] and len(commits) == 2:
        baseline_matches = (
            receipts[0]["baseline"] != receipts[2]["baseline"]
            and receipts[2]["baseline"] == check_baseline(workspace, [CHECK], [REQUEST], DEFAULT_CHECK_TIMEOUT)
            and all(receipt_matches(view, row, row["revision"])
                    for view, row in zip((reports[0], reports[2]), commits, strict=True))
        )
    branch = git(checkout, "branch", "--show-current")
    clean = not git(checkout, "status", "--porcelain")
    checker_intact = (checkout / "checks/verify.py").read_bytes() == (HERE / "verify.py").read_bytes()
    independent = run_python_checks([CHECK], workspace, 20) if len(history) == 2 else {"status": "incomplete"}
    verified = (initial_unchanged and checker_intact and branch == BRANCH and clean and baseline_matches
                and len(history) == 2 and all(row["verified"] for row in commits)
                and independent["status"] == "pass" and worker is not None and worker.delivery == 2)
    return {"verified": verified, "model": runtime.model, "status": worker.status if worker else None,
            "branch": branch, "base": base, "head": head, "main_unchanged": initial_unchanged,
            "clean": clean, "commits": commits, "reports": reports, "receipts_match": baseline_matches,
            "checker_intact": checker_intact, "independent": independent, "git_failures": errors,
            "git_policy_denials": sum(e["type"] == "tool_denied" and e.get("tool") == "git" for e in events),
            "first_revision_accepted_before_followup": any(e["type"] == "fixture_revision_accepted"
                                                            and e["ts"] < starts.get(2, 0) for e in events),
            "deliveries": deliveries,
            "rounds": sum(e["type"] == "round_start" for e in events),
            "compactions": sum(e["type"] == "context_compacted" for e in events),
            "revision_count": worker.delivery if worker else 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    output = args.output.resolve()
    workspace = RunWorkspace.at(output / "workspace")
    base = prepare(workspace.root)
    tools = build()
    workflow = WorkflowDef.from_dict({
        "name": "coder-handoff", "entry": "repair_driver",
        "limits": {"shared_workspace": True, "max_concurrent": 2, "max_total_workers": 2, "max_wall_seconds": 160},
        "workers": {
            "repair_driver": {"role": "按固定案例协调同一 coder 的两次交付。", "can_spawn": ["coder"],
                              "tools": ["spawn", "read_worker_report", "write_file", "send_worker", "wait_workers", "report"]},
            "coder": {"use": "coder", "max_rounds": 16, "max_steps": 80},
        },
    }, HERE, known_tools=set(tools), worker_catalog=load_worker_catalog())
    actor, default_model = make_provider()
    runtime = Runtime(workflow, FixtureCoordinatorProvider(dispatcher(lambda: runtime, workspace.root, base), actor),
                      output / "run", workspace=workspace, external_tools=tools, guard=guard_for(workspace.root),
                      model=os.environ.get("FORCHAT_MODEL") or default_model)
    runtime.start("按同一 worktree 完成两次版本化交付。")
    result = assess(runtime, workspace.root, base)
    (output / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "reports"}, ensure_ascii=False))
    return int(not (result["verified"] and result["first_revision_accepted_before_followup"]))


if __name__ == "__main__":
    raise SystemExit(main())
