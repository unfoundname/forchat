"""Read existing installation evidence without running an installer."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .atomic_file import read_regular_file
from .installed_binding import pinned_registration, read_config, registered
from .installed_delivery import (
    frozen_renderer_entry,
    installed_case_matches,
    installed_plan_digest,
    installed_startup_processes_match,
    installer_digest,
    isolated_assertions_match,
    isolated_case_identity,
    isolated_case_matches,
)
from .primitives import EventLog
from .workflow_package import SAFE_ID

_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RECEIPT = re.compile(r"artifacts/acceptance-[0-9a-f]{32}\.json")


def _read_record(root, name, *, expected_sha256=None):
    path = root / name
    resolved = path.resolve()
    if resolved != path.absolute() or not resolved.is_relative_to(root.resolve()):
        raise ValueError("安装验证记录路径越出受信运行目录")
    data = read_regular_file(path, 8 * 1024 * 1024)
    if data is None:
        raise ValueError("安装验证记录无法读取")
    if expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("独立 Windows 安装回执内容已变化")
    record = json.loads(data)
    if not isinstance(record, dict):
        raise ValueError("安装验证记录格式无效")
    return record


def _latest_installer(events):
    return next(((index, events[index]["manifest"]) for index in reversed(range(len(events)))
                 if events[index]["type"] == "installer_frozen"), (-1, {}))


def _installed_manifest(events):
    root = next((event["worker_id"] for event in events
                 if event["type"] == "worker_created" and not event.get("parent")), None)
    terminal = next((event for event in reversed(events) if event["type"] == "run_finished"), {})
    delivery = next((event for event in reversed(events)
                     if event["type"] == "report" and event.get("worker_id") == root), {})
    if terminal.get("status") != "done" or delivery.get("report", {}).get("verdict") != "PASS":
        raise ValueError("安装交付尚未独立签收")
    return _latest_installer(events)[1]


def _formal_startup_complete(run_dir, events, manifest, exe_name, executor):
    latest = {event["case"]: event for event in events if event["type"] == "installed_case" and event["formal"]}
    if not latest:
        return False
    guests = set()
    for event in latest.values():
        path = event.get("path")
        if not event["ok"] or not installed_case_matches(event, manifest) or not isinstance(path, str) or not _RECEIPT.fullmatch(path):
            return False
        receipt_hash = event.get("receipt_sha256")
        if executor is not None and (not isinstance(receipt_hash, str) or not _DIGEST.fullmatch(receipt_hash)):
            return False
        record = _read_record(run_dir, path, expected_sha256=receipt_hash if executor is not None else None)
        if (record.get("receipt") != event.get("receipt") or record.get("kind") != "passed"
                or record.get("case") != event["case"] or record.get("formal") is not True
                or record.get("ok") is not True or not installed_case_matches(record, manifest)):
            return False
        assertions = record.get("assertions", [])
        if (record.get("startup_processes") != event.get("startup_processes")
                or not installed_startup_processes_match(record, manifest, exe_name)
                or not assertions or any(step.get("status") != "passed" for step in assertions)):
            return False
        if executor is not None:
            plan = record.get("plan")
            if not isinstance(plan, dict) or plan.get("case") != event["case"]:
                return False
            plan_sha256 = installed_plan_digest(plan)
            identity = isolated_case_identity(executor, run_dir.name, event["receipt"], manifest, plan_sha256)
            proof = event.get("isolated_windows")
            if (event.get("plan_sha256") != plan_sha256 or proof != record.get("isolated_windows")
                    or not isolated_case_matches(proof, identity) or proof["guest_id"] in guests
                    or not isolated_assertions_match(run_dir, assertions, plan)):
                return False
            guests.add(proof["guest_id"])
    return True


def _candidate_problem(run, events, binding, manifest, commit, installer_sha256):
    if manifest.get("source_commit") != commit:
        return "安装回执缺少与整合候选完全一致的源码提交"
    if installer_sha256 is not None and manifest.get("installer_sha256") != installer_sha256:
        return "安装回执没有使用本轮签收的安装包"
    config, _, _ = read_config(Path(binding["config"]))
    payload = manifest.get("payload", {})
    renderer = frozen_renderer_entry(manifest) or "resources/app.asar"
    for name in (Path(config["exe"]).as_posix(), renderer):
        if not isinstance(payload.get(name), str) or not _DIGEST.fullmatch(payload[name]):
            return "安装回执缺少实际可执行件或渲染入口的载荷哈希"
    installer = run / "artifacts" / Path(manifest["installer"]).name
    if installer.resolve() != installer or installer_digest(installer) != manifest.get("installer_sha256"):
        return "发布安装件与冻结的安装文件不一致"
    executor = binding.get("isolated_windows_executor")
    if not _formal_startup_complete(run, events, manifest, config["exe"], executor):
        return "缺少当前安装件的真实首启和正式界面回执"
    if executor is None:
        return "现有安装交付回执未由宿主签发已授权隔离 Windows 目标的身份"
    return None


def in_run_installed_evidence_problem(run, events, binding, commit, installer_sha256, reviewer_id, reviewer_delivery,
                                      *, reviewer_template="installed_verify", require_report=True):
    """Verify the designated independent reviewer's same-run installation evidence."""
    if not isinstance(commit, str) or not _SHA.fullmatch(commit):
        return "无法核对整合候选的提交"
    if not isinstance(installer_sha256, str) or not _DIGEST.fullmatch(installer_sha256):
        return "无法核对本轮签收的安装包"
    if (not isinstance(reviewer_id, str) or not SAFE_ID.fullmatch(reviewer_id)
            or type(reviewer_delivery) is not int or reviewer_delivery < 1):
        return "无法核对本轮独立安装验收者及交付轮次"
    try:
        if run.resolve() != run or pinned_registration(run) != binding:
            return "安装交付未绑定本项目已注册的适配器"
        if not binding.get("isolated_windows_executor"):
            return "本项目尚未登记独立 Windows 执行器"
        events = list(events)
        if reviewer_template not in {"installed_verify", "final_verify"} or not any(
            event["type"] == "worker_created" and event.get("worker_id") == reviewer_id
            and event.get("template") == reviewer_template for event in events
        ):
            return "本轮安装验收回执未关联独立安装验收者"
        frozen_at, manifest = _latest_installer(events)
        if frozen_at < 0:
            return "缺少当前安装候选由本轮独立验收者提交的通过报告"
        if reviewer_template == "final_verify" and events[frozen_at].get("worker_id") != reviewer_id:
            return "当前安装件由另一独立验收实例冻结"
        reported_at = len(events)
        if require_report:
            reported_at, review = next(((index, events[index]) for index in reversed(range(len(events)))
                                       if events[index]["type"] == "report"
                                       and events[index].get("worker_id") == reviewer_id), (-1, {}))
            report = review.get("report", {})
            if (reported_at <= frozen_at or review.get("delivery") != reviewer_delivery
                    or report.get("verdict") != "PASS" or report.get("status") != "done"):
                return "缺少当前安装候选由本轮独立验收者提交的通过报告"
        cases = []
        for index, event in enumerate(events[frozen_at + 1:], start=frozen_at + 1):
            if (event["type"] != "installed_case" or event.get("worker_id") != reviewer_id
                    or event.get("delivery") != reviewer_delivery):
                continue
            if index > reported_at and event.get("formal"):
                return "本轮独立验收报告尚未覆盖最新安装回执"
            cases.append(event)
        return _candidate_problem(run, cases, binding, manifest, commit, installer_sha256)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return f"无法核对安装交付证据：{exc}"


def installed_evidence_problem(runs_root, requirement, commit, *, installer_sha256=None):
    """Recheck current package bytes and independent evidence at the release boundary."""
    if not isinstance(commit, str) or not _SHA.fullmatch(commit):
        return "无法核对整合候选的提交"
    try:
        run_id = requirement["installed_run_id"]
        if not isinstance(run_id, str) or not SAFE_ID.fullmatch(run_id):
            raise ValueError("安装交付运行编号无效")
        run = runs_root.resolve() / run_id
        if run.resolve() != run or not run.is_dir():
            return "安装交付运行尚不可读"
        binding = registered(Path(requirement["profile"]), requirement["project_id"])
        if _read_record(run, "workflow.json").get("name") != "installed-delivery":
            return "所选运行不是安装交付"
        if not (run / "installed-project.json").is_file():
            return "旧安装记录缺少由宿主冻结的项目登记，无法核对适配器身份"
        if pinned_registration(run) != binding:
            return "安装交付未绑定本项目已注册的适配器"
        events = list(EventLog.iter_existing(run, require_complete=True))
        manifest = _installed_manifest(events)
        return _candidate_problem(run, events, binding, manifest, commit, installer_sha256)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return f"无法核对安装交付证据：{exc}"
