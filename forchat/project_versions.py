"""Durable identities and delivery evidence for accepted project snapshots."""
from __future__ import annotations

import json
import re
import shutil
from hashlib import sha256
from pathlib import Path
from time import time
from urllib.parse import quote

from .atomic_file import write_atomic_bytes, write_atomic_text
from .check_evidence import candidate_fingerprints, file_fingerprints
from .input_snapshot import freeze_input_tree, tree_sha256
from .primitives import EventLog
from .primitives.check_receipt import matching_manifest, scope_baseline
from .primitives.run_delivery import PublishedRunReport, current_run_report, delivery_file
from .primitives.worker_events import RunCompletion, WorkerEventView, project_worker_events
from .project_input import excluded_input_name, input_filter, is_build_output_name
from .run_batch import RunBatch
from .run_report import write_run_report


MAINTENANCE_RUN = re.compile(r"project-maintenance-[0-9a-f]{16}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".ico"}
_ARCHIVES = {".zip", ".gz", ".tar", ".7z", ".rar"}
_PROOF_FILENAME = "project-version.json"


def is_version_run(run_id: object) -> bool:
    return bool(isinstance(run_id, str) and (MAINTENANCE_RUN.fullmatch(run_id) or RunBatch.batch_for_run(run_id)))


def frozen_version_source(directory: Path, run_id: str) -> Path | None:
    if not is_version_run(run_id):
        return None
    snapshot = directory / "versions" / run_id
    try:
        return snapshot if snapshot.resolve() == snapshot and snapshot.is_dir() else None
    except (OSError, RuntimeError):
        return None


def _valid_identity(run_id, digest) -> bool:
    return bool(is_version_run(run_id) and isinstance(digest, str) and _DIGEST.fullmatch(digest))


def _valid_check(item: object) -> bool:
    return (isinstance(item, dict) and not set(item) - {"name", "status", "detail"}
            and isinstance(item.get("name"), str) and isinstance(item.get("detail", ""), str)
            and item.get("status") in ("pass", "fail", "skipped", "info"))


def _archived_proof_path(directory: Path, run_id: str) -> Path:
    return directory / "evidence" / run_id / _PROOF_FILENAME


def store_version_proof(directory: Path, run: Path, record: dict, expected: dict, finished_at: float,
                        *, project_state: dict) -> None:
    archive = _archived_proof_path(directory, run.name)
    if archive.resolve() != archive:
        raise ValueError("项目验收证明目录不能经过链接")
    previous_id, previous_digest = project_state.get("accepted_run_id"), project_state.get("accepted_sha256")
    previous = None
    if _valid_identity(previous_id, previous_digest):
        previous = {"run_id": previous_id, "sha256": previous_digest}
    data = {"schema_version": 2, "project_id": directory.name, "finished_at": finished_at,
            **record, "candidate_files": expected, "previous_accepted": previous}
    content = json.dumps(data, ensure_ascii=False, indent=2)
    write_atomic_text(run / _PROOF_FILENAME, content)
    write_atomic_text(archive, content)


def _read_version_proof(proof: Path, project_id: str, run_id: str, digest: str | None = None) -> dict:
    try:
        if proof.resolve() != proof or not proof.is_file():
            return {}
        info = proof.stat()
        if info.st_size >= 1024 * 1024:
            return {}
        value = json.loads(proof.read_text(encoding="utf-8"))
        if (isinstance(value, dict) and value.get("run_id") == run_id and value.get("project_id") == project_id
                and _valid_identity(run_id, value.get("accepted_sha256"))
                and (digest is None or value["accepted_sha256"] == digest)):
            stamp = value.get("accepted_at")
            if (value.get("schema_version") != 2 or type(stamp) not in (int, float)
                    or not 0 < stamp <= 8_640_000_000_000):
                value["accepted_at"] = info.st_mtime
            return value
    except (OSError, RuntimeError, ValueError):
        pass
    return {}


def _version_proof(directory: Path, run_id: str, runs: Path, digest: str | None = None) -> dict:
    archived = _read_version_proof(_archived_proof_path(directory, run_id), directory.name, run_id, digest)
    if archived.get("schema_version") == 2:
        return archived
    return _read_version_proof(runs / run_id / _PROOF_FILENAME, directory.name, run_id, digest)


def _version_number(metadata: dict) -> int | None:
    number = metadata.get("number")
    return number if metadata.get("schema_version") == 2 and type(number) is int and number > 0 else None


def _archived_publication(snapshot: Path, metadata: dict) -> dict | None:
    proof = metadata.get("publication")
    if not isinstance(proof, dict) or set(proof) != {
        "worker_id", "verification_worker_id", "verification_delivery", "manifest",
        "manifest_sha256", "baseline", "files",
    }:
        return None
    if (not isinstance(proof["worker_id"], str) or not proof["worker_id"]
            or proof["verification_worker_id"] != metadata.get("reviewer_id")
            or type(proof["verification_delivery"]) is not int or proof["verification_delivery"] < 1):
        return None
    manifest, files = proof["manifest"], proof["files"]
    if not isinstance(manifest, str) or not isinstance(files, dict) or not files:
        return None
    location = _artifact_location("workspace/" + manifest)
    if location is None:
        return None
    path = snapshot.joinpath(*location.parts[1:])
    try:
        if path.resolve() != path or not path.is_file():
            return None
        payload = path.read_bytes()
        if (sha256(payload).hexdigest() != proof["manifest_sha256"]
                or not matching_manifest(payload, {"baseline": proof["baseline"], "candidate_files": files})
                or candidate_fingerprints(snapshot, list(files)) != files):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return proof


def _restored_version(snapshot: Path, digest: str, metadata: dict, fallback_reviewer=None) -> dict:
    reviewer = metadata.get("reviewer_id") or fallback_reviewer
    checks = [{"name": "独立验收", "status": "pass", "detail": reviewer}] if reviewer else []
    accepted_at = metadata["accepted_at"] if metadata else snapshot.stat().st_mtime
    summary = ""
    artifacts = []
    if metadata.get("schema_version") == 2:
        if isinstance(text := metadata.get("summary"), str):
            summary = text
        if isinstance(recorded := metadata.get("checks"), list) and all(map(_valid_check, recorded)):
            checks = recorded
        # Preserve the original artifact positions used by download URLs.
        if isinstance(recorded := metadata.get("artifacts"), list) and all(map(_registered_location, recorded)):
            artifacts = recorded
    record = {
        "run_id": snapshot.name, "number": _version_number(metadata), "accepted_sha256": digest,
        "base_run_id": metadata.get("base_run_id"), "base_sha256": metadata.get("base_sha256"),
        "reviewer_id": reviewer, "accepted_at": accepted_at, "summary": summary, "checks": checks, "artifacts": artifacts,
    }
    if type(order := metadata.get("finished_order")) is int and order > 0:
        record["finished_order"] = order
    if metadata.get("schema_version") == 2 and RunBatch.batch_for_run(snapshot.name):
        if publication := _archived_publication(snapshot, metadata):
            record["publication"] = publication
    return record


def _recover_other_versions(directory: Path, snapshots: Path, runs: Path, head_number: int,
                            history: list[dict]) -> list[dict]:
    seen = {row["run_id"] for row in history}
    existing = {row["number"] for row in history}
    candidates = {}
    ambiguous = set()
    try:
        entries = list(snapshots.iterdir())
    except OSError:
        return []
    for snapshot in entries:
        if snapshot.name in seen or not is_version_run(snapshot.name):
            continue
        if frozen_version_source(directory, snapshot.name) is None:
            continue
        metadata = _version_proof(directory, snapshot.name, runs)
        number = _version_number(metadata)
        if number is None or number >= head_number or number in existing or number in ambiguous:
            continue
        if number in candidates:
            # Two proofs for one number cannot establish which one was committed.
            candidates.pop(number)
            ambiguous.add(number)
        else:
            candidates[number] = _restored_version(snapshot, metadata["accepted_sha256"], metadata)
    return list(candidates.values())


def recover_version_history(state: dict, directory: Path, runs: Path) -> list[dict]:
    """Restore the committed head and earlier accepted versions, including prior forks."""
    run_id, digest = state.get("accepted_run_id"), state.get("accepted_sha256")
    snapshots = directory / "versions"
    history = []
    seen = set()
    legacy_head_number = None
    while _valid_identity(run_id, digest) and run_id not in seen:
        snapshot = snapshots / run_id
        metadata = _version_proof(directory, run_id, runs, digest)
        if not metadata and frozen_version_source(directory, run_id) is None:
            break
        seen.add(run_id)
        default_reviewer = state.get("accepted_reviewer_id") if not history else None
        record = _restored_version(snapshot, digest, metadata, default_reviewer)
        history.append(record)
        previous = metadata.get("previous_accepted")
        if "previous_accepted" not in metadata:
            legacy_head_number = legacy_head_number or record["number"]
        elif previous is None:
            break
        elif isinstance(previous, dict) and record["number"] is not None:
            prior_id, prior_digest = previous.get("run_id"), previous.get("sha256")
            if _valid_identity(prior_id, prior_digest) and prior_id not in seen:
                proof = _version_proof(directory, prior_id, runs, prior_digest)
                ordinal = _version_number(proof)
                if proof and (ordinal is None or ordinal < record["number"]):
                    run_id, digest = prior_id, prior_digest
                    continue
        # An unavailable predecessor does not prove any other snapshot with its number.
        # The development base may still identify an older accepted snapshot exactly.
        run_id, digest = metadata.get("base_run_id"), metadata.get("base_sha256")
    for position, row in enumerate(reversed(history), start=1):
        row["number"] = row["number"] or position
    if (legacy_head_number is not None
            and sum(row["number"] <= legacy_head_number for row in history) < legacy_head_number):
        history.extend(_recover_other_versions(directory, snapshots, runs, legacy_head_number, history))
    return sorted(history, key=lambda row: row["number"])


def version_record(state: dict, version_id: str) -> dict:
    if is_version_run(version_id):
        for row in state.get("versions", []):
            if row["run_id"] == version_id and _valid_identity(version_id, row.get("accepted_sha256")):
                return row
    raise LookupError("找不到此项目已验收的版本")


def _artifact_location(value: object) -> Path | None:
    if not isinstance(value, str) or any(char in value for char in "\\:\0"):
        return None
    parts = value.split("/")
    if (all(part and part not in (".", "..") and (not excluded_input_name(part)
            or parts[0] == "workspace" and is_build_output_name(part)) for part in parts)
            and (parts == ["report.md"] or len(parts) > 1 and parts[0] in ("artifacts", "workspace"))):
        return Path(*parts)
    return None


def _registered_location(item: object) -> Path | None:
    if not isinstance(item, dict) or set(item) != {"path", "name", "type", "sha256"}:
        return None
    if (not isinstance(item["name"], str) or item["type"] not in ("image", "archive", "report", "text")
            or not isinstance(item["sha256"], str) or not _DIGEST.fullmatch(item["sha256"])):
        return None
    return _artifact_location(item["path"])


def _artifact_kind(path: Path) -> str:
    if path.suffix.lower() in _IMAGES:
        return "image"
    if path.suffix.lower() in _ARCHIVES:
        return "archive"
    return "report" if path.name.lower() == "report.md" else "text"


def _version_file(directory: Path, identity: str, location: Path) -> Path:
    if location.parts[0] == "workspace":
        return directory / "versions" / identity / Path(*location.parts[1:])
    return directory / "evidence" / identity / location


def _report_view(run: Path, finished_at: float) -> WorkerEventView:
    view = project_worker_events(EventLog.iter_existing(run, require_complete=True))
    if not view.event_count:
        view.completion = RunCompletion(finished_at)
    elif view.completion is not None and view.completion.at != finished_at:
        view.completion = None
    return view


def _archive_run_report(run: Path, view: WorkerEventView) -> PublishedRunReport | None:
    if view.completion is None:
        return None
    summary = str((view.latest_report(root_only=True) or {}).get("summary") or "")
    report = current_run_report(run, view.completion, finished=view.finished, summary=summary)
    if report is not None:
        return report
    path = run / "report.md"
    try:
        if (not run.is_symlink() and run.resolve().parent == run.parent.resolve()
                and not path.is_symlink()
                and (not path.exists() or delivery_file(run, "report.md") is not None)):
            # Report publication may have completed after the initial probe.
            if (report := current_run_report(run, view.completion, finished=view.finished, summary=summary)) is None:
                write_run_report(run)
            else:
                return report
    except Exception:
        # Acceptance does not depend on rendering the supplementary Markdown report.
        pass
    return current_run_report(run, view.completion, finished=view.finished, summary=summary)


def freeze_version_evidence(directory: Path, run: Path, delivery: dict, *, finished_at: float,
                            verified_candidates: dict | None = None,
                            report_view: WorkerEventView | None = None) -> list[dict]:
    """Bind available delivery files to the snapshot or an ordinary, verified report copy."""
    sources = {f"workspace/{name}": digest for name, digest in (verified_candidates or {}).items()}
    for item in delivery.get("files", []):
        sources.setdefault(item.get("location"), item.get("sha256"))
    report = _archive_run_report(run, report_view if report_view is not None else _report_view(run, finished_at))
    sources.pop("report.md", None)
    if report is not None:
        sources = {"report.md": sha256(report.content).hexdigest(), **sources}
    records = []
    for declared, expected in sources.items():
        location = _artifact_location(declared)
        if location is None:
            continue
        target = _version_file(directory, run.name, location)
        if location.as_posix() == "report.md" and report is not None:
            if target.resolve() != target:
                continue
            write_atomic_bytes(target, report.content)
        elif location.parts[0] != "workspace":
            source = delivery_file(run, location.as_posix())
            if source is None or target.resolve() != target:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        if target.resolve() != target or not target.is_file():
            continue
        fingerprints = file_fingerprints(target.parent, [target.name]) or {}
        digest = fingerprints.get(target.name)
        if digest is None or expected and digest != expected:
            continue
        records.append({"path": location.as_posix(), "name": target.name,
                        "type": _artifact_kind(location), "sha256": digest})
        if len(records) >= 100:
            break
    return records


def accepted_artifact(directory: Path, row: dict, index: int) -> tuple[dict, Path] | None:
    items = row.get("artifacts", [])
    if not 0 <= index < len(items):
        return None
    item = items[index]
    location = _registered_location(item)
    if location is None:
        return None
    path = _version_file(directory, row["run_id"], location)
    return (item, path) if path.resolve() == path and path.is_file() else None


def _restore_prepared_version(directory: Path, snapshot: Path, base: dict, proof: dict, *,
                              reviewer: str, expected: dict, number: int, finished_at: float,
                              completion: RunCompletion | None) -> dict:
    if (finished_at <= 0 or _version_number(proof) != number
            or proof.get("finished_at") != finished_at or proof.get("reviewer_id") != reviewer
            or proof.get("candidate_files") != expected or proof.get("base_run_id") != base.get("base_run_id")
            or proof.get("base_sha256") != base.get("base_sha256")):
        raise ValueError("本轮候选工作区不可读取，且无法核对已归档版本")
    order = proof.get("finished_order")
    if ((order is not None and (completion is None or order != completion.order))
            or (order is None and completion is not None and completion.timestamp_repeated)):
        raise ValueError("待登记版本的阶段记录与本轮运行不一致")
    digest = proof["accepted_sha256"]
    if tree_sha256(snapshot) != digest:
        raise ValueError("待登记版本的冻结快照哈希不匹配")
    record = _restored_version(snapshot, digest, proof)
    if (record["checks"] != proof.get("checks") or record["artifacts"] != proof.get("artifacts")
            or not isinstance(proof.get("summary"), str)):
        raise ValueError("待登记版本的归档记录无效")
    for index, item in enumerate(record["artifacts"]):
        found = accepted_artifact(directory, record, index)
        if found is None:
            raise ValueError("待登记版本缺少归档文件")
        _, path = found
        if file_fingerprints(path.parent, [path.name]) != {path.name: item["sha256"]}:
            raise ValueError("待登记版本的归档文件哈希不匹配")
    return record


def prepare_version_record(directory: Path, run: Path, graph: dict, base: dict, *,
                           reviewer: str, expected: dict, number: int, finished_at: float,
                           receipt: dict | None = None) -> dict:
    run_directory = run.resolve()
    workspace = run_directory / "workspace"
    snapshot = directory / "versions" / run.name
    if snapshot.resolve() != snapshot:
        raise ValueError("项目版本目录不能经过链接")
    report_view = _report_view(run, finished_at)
    record = None
    if MAINTENANCE_RUN.fullmatch(run.name) and expected and snapshot.is_dir():
        proof = _version_proof(directory, run.name, run_directory.parent)
        if proof.get("schema_version") == 2:
            record = _restore_prepared_version(directory, snapshot, base, proof,
                                               reviewer=reviewer, expected=expected,
                                               number=number, finished_at=finished_at,
                                               completion=report_view.completion)
    if record is None and not workspace.is_dir():
        if not MAINTENANCE_RUN.fullmatch(run.name) or workspace.exists() or workspace.is_symlink():
            raise ValueError("本轮候选工作区不可读取")
        raise ValueError("本轮候选工作区不可读取，且无法核对已归档版本")
    verified = list(expected)
    if receipt is not None:
        verified.extend(receipt["baseline_files"])
        verified.extend(check["script"] for check in receipt["checks"])
    digest = record["accepted_sha256"] if record is not None else freeze_input_tree(
        workspace, snapshot, ignore=input_filter(workspace, use_git=False, verified_outputs=verified),
    )
    if expected and candidate_fingerprints(snapshot, list(expected)) != expected:
        raise ValueError("本轮候选与验收回执中的文件摘要不一致")
    if receipt is not None and scope_baseline(snapshot, receipt) != receipt["baseline"]:
        raise ValueError("冻结版本的验收基准与本轮独立回执不一致")
    return record if record is not None else _accepted_version_record(
        directory, run, graph, base, reviewer=reviewer, digest=digest, number=number,
        finished_at=finished_at, verified_candidates=expected, report_view=report_view,
    )


def _accepted_version_record(directory: Path, run: Path, graph: dict, base: dict, *,
                             reviewer: str, digest: str, number: int, finished_at: float,
                             verified_candidates: dict, report_view: WorkerEventView) -> dict:
    delivery = graph.get("delivery") or {}
    checks = [{"name": "独立验收", "status": "pass", "detail": reviewer}]
    for check in delivery.get("checks", []):
        if check["worker"] == reviewer and check["status"] in ("signed", "passed"):
            checks.extend({"name": name, "status": "pass"} for name in check["names"])
    record = {
        "run_id": run.name, "number": number, "base_run_id": base.get("base_run_id"),
        "base_sha256": base.get("base_sha256"),
        "accepted_at": graph.get("last_ts") or time(), "accepted_sha256": digest,
        "reviewer_id": reviewer, "summary": str(delivery.get("summary") or "")[:20_000],
        "checks": checks, "artifacts": freeze_version_evidence(
            directory, run, delivery, finished_at=finished_at, verified_candidates=verified_candidates,
            report_view=report_view,
        ),
    }
    if report_view.completion is not None and report_view.completion.order is not None:
        record["finished_order"] = report_view.completion.order
    return record


def accepted_version_view(project_id: str, row: dict) -> dict:
    identity = row["run_id"]
    base_url = f"/projects/{quote(project_id, safe='')}/versions/{identity}/artifacts"
    artifacts = [{**item, "url": f"{base_url}/{index}"} for index, item in enumerate(row["artifacts"])]
    report = {"title": "验收报告", "summary": row["summary"], "checks": row["checks"]}
    if original := next((item["url"] for item in artifacts if item["path"] == "report.md"), None):
        report["url"] = original
    result = {
        "commit": identity, "kind": "accepted", "branch": "", "role": "delivered",
        "versionNumber": row["number"], "title": f"v{row['number']}", "runId": identity,
        "parentRunId": row["base_run_id"], "snapshotSha256": row["accepted_sha256"],
        "acceptedAt": row["accepted_at"], "reviewerId": row.get("reviewer_id"), "summary": row["summary"],
        "report": report, "artifacts": artifacts,
    }
    proof = row.get("publication")
    if RunBatch.batch_for_run(identity) and isinstance(proof, dict):
        manifest, digest = proof.get("manifest"), proof.get("manifest_sha256")
        path = f"workspace/{manifest}" if isinstance(manifest, str) else None
        if _artifact_location(path) is not None and isinstance(digest, str) and _DIGEST.fullmatch(digest):
            result["publicationManifest"] = next(
                (item for item in artifacts if item["path"] == path and item.get("sha256") == digest), None,
            )
    return result
