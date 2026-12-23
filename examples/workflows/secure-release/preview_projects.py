"""Attach actual local release outcomes and their evidence to a ForChat profile."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from forchat import subproc
from forchat.atomic_file import write_atomic_bytes
from forchat.env_scrub import clean_environ
from forchat.input_snapshot import freeze_input_tree
from forchat.primitives import EventLog
from forchat.primitives.run_delivery import delivery_file
from forchat.primitives.worker_events import project_worker_events
from forchat.run_report import write_run_report
from forchat.session_store import SessionStore

from local_release import active, site_directory, version_directory, write_json


SITES = {"pianke": ("片刻", "published"), "delivery-guide": ("项目指南", "blocked"),
         "dot-workbench": ("Dot 工作台", "rolled_back")}
LABELS = {"published": "已发布", "blocked": "安全门禁拦截", "rolled_back": "上线检查失败，已回滚"}
PHASES = {"before": "原版本健康检查", "candidate-home": "候选首页", "candidate-health": "候选上线健康检查",
          "after-block": "拦截后原版本复验", "after-rollback": "回滚后原版本复验"}


def seed_projects(profile: Path) -> SessionStore:
    store = SessionStore(profile / ".sessions")
    store.ensure_projects([{"id": site, "name": name} for site, (name, _) in SITES.items()])
    return store


def _git(repo: Path, argv: list[str]) -> str:
    env = {key: value for key, value in clean_environ().items() if not key.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    completed = subproc.run([
        "git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
        "-c", "user.name=ForChat", "-c", "user.email=release-preview@localhost",
        "-c", f"core.hooksPath={repo / '.no-hooks'}", *argv,
    ], cwd=repo, timeout=50, env=env)
    if completed.returncode:
        raise ValueError(f"项目证据快照的 Git 操作失败：{completed.stderr.strip()[:240]}")
    return completed.stdout.strip()


def _snapshot_repo(repo: Path, source: Path) -> str:
    # This index represents the evidence snapshot, not a change to either active site.
    digest = freeze_input_tree(source, repo / "site")
    if not (repo / ".git").is_dir():
        _git(repo, ["init", "--template=", "--initial-branch=reviewed"])
        _git(repo, ["add", "--force", "--", "site"])
        _git(repo, ["commit", "-m", f"Local release evidence {digest}"])
    if _git(repo, ["status", "--porcelain", "--", "site"]):
        raise ValueError("项目证据快照已被修改")
    return _git(repo, ["rev-parse", "HEAD"])


def _validate(releases: Path, profile: Path, site: str, status: str, batch_id: str | None) -> tuple[Path, Path, dict, bytes]:
    state = site_directory(releases, site)
    payload = (state / "outcome.json").read_bytes()
    outcome = json.loads(payload)
    run = Path(outcome["run_dir"])
    if run.resolve(strict=True) != run or run.parent != (profile / ".runs").resolve():
        raise ValueError(f"{site} 的运行路径不在此试点的工作区")
    if batch_id and not run.name.startswith(f"batch-{batch_id}-"):
        raise ValueError(f"{site} 的发布证据属于另一批运行")
    if outcome["site"] != site or outcome["status"] != status or active(state) != outcome["after"]:
        raise ValueError(f"{site} 的发布结论与当前状态不符")
    url = urlsplit(outcome["url"])
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port
            or url.username or url.password or url.query or url.fragment or url.path != f"/{site}/"):
        raise ValueError("发布证据必须使用该站点的本机 HTTP 地址")
    phases = {row["phase"]: row for row in outcome["probes"]}
    if not phases.get("before", {}).get("ok"):
        raise ValueError("缺少上线前原版本健康证据")
    restored = phases.get("after-block" if status == "blocked" else "after-rollback", {})
    candidate_health = phases.get("candidate-health", {})
    if status == "published":
        valid = bool(outcome["proof"] and outcome["before"] != outcome["after"] == outcome["candidate"]
                     and candidate_health.get("ok") and phases.get("candidate-home", {}).get("ok"))
    elif status == "blocked":
        valid = bool(outcome.get("block_kind") == "security-policy" and restored.get("ok")
                     and outcome["checks"]["issues"] and outcome["workflow"]["policy_blocked_workers"]
                     and outcome["before"] == outcome["after"] and not candidate_health)
    else:
        valid = bool(outcome["proof"] and candidate_health.get("ok") is False and restored.get("ok")
                     and outcome["candidate"] != outcome["before"] == outcome["after"])
    if not valid:
        raise ValueError(f"{site} 缺少与发布结论对应的验收证据")
    return state, run, outcome, payload


def _checks(outcome: dict) -> list[dict]:
    checks = [{"name": "安全发布门禁", "status": "fail" if outcome["status"] == "blocked" else "pass",
               "detail": "、".join(f"{item.get('rule', '政策')} · {item.get('path', '')}"
                                 for item in outcome["checks"]["issues"]) or "冻结检查及候选摘要匹配"}]
    for probe in outcome["probes"]:
        release = probe.get("release") or "未取得版本标识"
        checks.append({"name": PHASES.get(probe["phase"], probe["phase"]),
                       "status": "pass" if probe["ok"] else "fail",
                       "detail": f"HTTP {probe.get('status_code')} · {release}"})
    return checks


def _save_artifact(root: Path, commit: str, filename: str, payload: bytes, *, name: str, kind: str) -> dict:
    target = root / commit / filename
    write_atomic_bytes(target, payload)
    return {"name": name, "path": f"{commit}/{filename}", "type": kind,
            "sha256": hashlib.sha256(payload).hexdigest()}


def _security_report(view) -> bytes:
    reviewers = [(worker_id, row["report"]) for worker_id, row in view.workers.items()
                 if row["template"] == "review" and row["report"]]
    if not reviewers:
        raise ValueError("本轮缺少实际安全复核 Worker 的报告")
    details = [{"worker_id": worker_id, **{key: report[key] for key in ("verdict", "summary", "check_receipt")
                if key in report}} for worker_id, report in reviewers]
    return (json.dumps(details, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _register_site(store: SessionStore, profile: Path, releases: Path, site: str, name: str, status: str,
                   batch_id: str | None = None) -> dict:
    state, run, outcome, evidence = _validate(releases, profile, site, status, batch_id)
    view = project_worker_events(EventLog.iter_existing(run))
    if view.finished is None:
        raise ValueError(f"{site} 没有已完成的 ForChat 运行")
    report = run / "report.md"
    if not report.is_file():
        report = write_run_report(run)
    candidate = outcome["candidate"]
    source = version_directory(state, candidate) if candidate else (run / "workspace" / "site")
    repo = profile / "release-evidence" / site / "repositories" / run.name
    commit = _snapshot_repo(repo, source)
    root = profile / "release-evidence" / site / "artifacts"
    title = f"{name} · {LABELS[status]}"
    summary = f"{outcome['reason']}。当前版本 `{outcome['after']}`。\n\n[打开本机站点]({outcome['url']})"
    checks = _checks(outcome)
    review = view.latest_report(root_only=True) or {}
    lines = [f"# {title}", "", summary, "", f"ForChat 运行 `{run.name}`", "",
             f"原版本 `{outcome['before']}`", "", f"候选发布摘要 `{candidate or '安全门禁已拦截'}`", "",
             "## 实际验收", ""]
    for check in checks:
        lines.append(f"- {check['name']} · {'通过' if check['status'] == 'pass' else '失败'} · {check['detail']}")
    if review.get("summary"):
        lines.extend(["", "## ForChat 工作流摘要", "", str(review["summary"])])
    resources = [
        ("release-report.md", ("\n".join(lines) + "\n").encode("utf-8"), "发布验收报告", "report"),
        ("outcome.json", evidence, "发布与探针证据", "text"),
        ("forchat-run-report.md", report.read_bytes(), "真实模型运行报告", "text"),
        ("security-review.json", _security_report(view), "安全复核 Worker 报告", "text"),
    ]
    for worker_id, worker in view.workers.items():
        if worker["template"] != "review":
            continue
        for location in (worker["report"] or {}).get("artifacts", []):
            if location.endswith("-security-review.md") and (original := delivery_file(run, location)):
                resources.append((f"{worker_id}-review.md", original.read_bytes(), "安全复核 Worker 原文", "text"))
                break
    if outcome.get("proof"):
        proof = outcome["proof"]
        manifest = delivery_file(run, "workspace/" + proof["manifest"])
        if manifest is None:
            raise ValueError("找不到此次发布的交付清单")
        payload = manifest.read_bytes()
        if hashlib.sha256(payload).hexdigest() != proof["manifest_sha256"]:
            raise ValueError("交付清单已变化，拒绝挂载")
        resources.append(("delivery.json", payload, "独立验收交付清单", "text"))
    artifacts = [_save_artifact(root, commit, filename, content, name=label, kind=kind)
                 for filename, content, label, kind in resources]
    write_json(store.root / "project-previews" / f"{site}.json", {
        "repo": str(repo), "evidenceRoot": str(root), "versions": [{
            "commit": commit, "branch": "reviewed", "title": LABELS[status],
            "role": "delivered" if status == "published" else "candidate",
            "summary": "证据快照 · " + outcome["reason"],
            "runId": run.name, "report": {"title": title, "summary": summary, "checks": checks},
            "artifacts": artifacts,
        }],
    })
    if not store.session_for_run(run.name):
        session = store.create(title, project_id=site, project_name=name, source={"release_run_id": run.name})
        store.attach_run(session["id"], run.name, link_brief=False)
    return {"id": site, "title": title, "status": status, "run_id": run.name, "version": commit, "url": outcome["url"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--releases", type=Path)
    parser.add_argument("--batch-id", help="Require outcomes from this exact ForChat batch")
    args = parser.parse_args()
    profile = args.profile.resolve()
    store = seed_projects(profile)
    if args.releases:
        releases = args.releases.resolve(strict=True)
        projects = [_register_site(store, profile, releases, site, name, status, args.batch_id)
                    for site, (name, status) in SITES.items()]
        print(json.dumps(projects, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
