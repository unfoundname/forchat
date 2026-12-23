"""Compact delivery details collected alongside the worker graph."""
from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from ..atomic_file import open_resolved_file
from ..secrets_runtime import redact_secrets
from .check_receipt import matching_manifest, receipt_fields
from .worker_events import WORKER_PENDING_EVENTS, RunCompletion, WorkerEventView

_DELIVERY_BOUNDARIES = WORKER_PENDING_EVENTS | {"worker_started"}
_REPORT_STAMP_PREFIX = "<!-- forchat-run-finished: "
_PHASE_REPORT = re.compile(r"report-[0-9a-f]{64}\.md")


def _notes(source, field, limit=48):
    items = source.get(field)
    if not isinstance(items, list):
        return []
    return [redact_secrets(item)[:4000] for item in items[:limit] if isinstance(item,str) and item.strip()]


@dataclass(frozen=True)
class PublishedRunReport:
    path: Path
    content: bytes


def run_report_stamp(completion: RunCompletion | None) -> str:
    identity = "unfinished" if completion is None else float(completion.at).hex()
    if completion is not None and completion.order is not None:
        identity += f":{completion.order}"
    return f"{_REPORT_STAMP_PREFIX}{identity} -->"


def phase_report_name(completion: RunCompletion) -> str:
    identity = sha256(run_report_stamp(completion).encode("ascii")).hexdigest()
    return f"report-{identity}.md"


def delivery_file(run_dir: Path, location: str) -> Path | None:
    """Serve only ordinary files in the run's artifact/workspace roots or its report."""
    path = Path(location)
    if (path.anchor or not path.parts or any(p in (".", "..") or ":" in p for p in path.parts)
            or path.parts[0] not in ("workspace", "artifacts")
            and location != "report.md" and not _PHASE_REPORT.fullmatch(location)):
        return None
    try:
        root = run_dir.resolve()
        if run_dir.is_symlink() or root.parent != run_dir.parent.resolve():
            return None
        target = root.joinpath(path)
        # Also rejects a junction or symlink to another run or to a secret
        # elsewhere within this workspace.
        if target.resolve() == target and target.is_file():
            return target
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def current_run_report(
    run_dir: Path, completion: RunCompletion | None, *, finished: dict | None = None, summary: str = "",
) -> PublishedRunReport | None:
    """Read the ordinary report or its phase-specific copy for this completion."""
    if completion is None:
        return None

    expected = run_report_stamp(completion).encode("ascii")
    filenames = ["report.md", phase_report_name(completion)]
    if not completion.timestamp_repeated:
        legacy = RunCompletion(completion.at)
        legacy_stamp = run_report_stamp(legacy).encode("ascii")
        if completion.order is not None:
            filenames.append(phase_report_name(legacy))
    else:
        legacy_stamp = None
    for location in filenames:
        try:
            with open_resolved_file(lambda: delivery_file(run_dir, location)) as (path, handle, identity):
                data = handle.read()
        except (OSError, RuntimeError, ValueError):
            continue
        lines = data.split(b"\n", 2)
        stamp = lines[1].rstrip(b"\r") if len(lines) > 1 else b""
        if stamp == expected or stamp == legacy_stamp:
            return PublishedRunReport(path, data)
        if (completion.timestamp_repeated or location != "report.md"
                or stamp.startswith(_REPORT_STAMP_PREFIX.encode("ascii"))):
            continue
        if identity.st_mtime >= completion.at or (
            identity.st_mtime + 1 >= completion.at and finished is not None and summary
            and _legacy_report_matches(data, finished, summary)
        ):
            return PublishedRunReport(path, data)
    return None


def _legacy_report_matches(data: bytes, finished: dict, summary: str) -> bool:
    # Some older generators finished rendering before recording run_finished.
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").rstrip()
    heading = text.splitlines()[:13]
    expected = [
        f"- status: `{finished.get('status') or 'done'}`",
        f"- elapsed: `{float(finished.get('elapsed') or 0):.1f}s`",
        f"- tokens: `{finished.get('total_tokens', 0)}/{finished.get('budget_limit', 0)}`",
    ]
    return all(line in heading for line in expected) and text.endswith("## Final summary\n\n" + summary.rstrip())


def _locate(run_dir: Path, row: dict, path: str, execution_root: Path | None = None) -> str | None:
    relative = Path(path)
    if relative.anchor or ".." in relative.parts or not relative.parts:
        return None
    if relative.parts[0] == "artifacts":
        location = relative.as_posix()
    else:
        workspace = run_dir.resolve() / "workspace"
        bound = Path(row["workspace_path"]) if row.get("workspace_path") else workspace
        # Bound-project workers report the actual checkout used for execution.
        # Map their relative file name into the run's archived copy for downloads.
        if execution_root is not None and bound.is_relative_to(execution_root):
            bound = workspace / bound.relative_to(execution_root)
        # Older records store ".runs/<id>/workspace[/workers/<id>]".
        # Re-anchor that run-owned suffix when a history has been moved.
        if not bound.is_relative_to(workspace):
            for i in range(len(bound.parts) - 1):
                if bound.parts[i:i+2] == (run_dir.name, "workspace"):
                    bound = workspace.joinpath(*bound.parts[i+2:])
                    break
        if not bound.is_relative_to(workspace):
            return None
        location = (Path("workspace") / bound.relative_to(workspace) / relative).as_posix()
    return location if delivery_file(run_dir, location) else None


def _project_check(report: dict, event: dict, delivery: int) -> tuple[str | None, dict]:
    signed = report.get("check_receipt")
    passed = event.get("passed")
    raw = event.get("receipt") if passed is True else signed
    receipt = receipt_fields({"delivery": delivery, **raw}) if isinstance(raw, dict) else receipt_fields({})
    if event.get("type") == "checks_invalidated":
        return "invalidated", receipt
    if passed is False:
        return "failed", receipt
    if isinstance(signed, dict) and signed and (not event or receipt_fields(signed) == receipt):
        return "signed", receipt
    return ("passed" if passed is True else None), receipt


class RunDeliveryProjection:
    def __init__(self):
        self._execution_root = None
        self._rounds = {}
        self._checks = {}
        self._attachments = {}

    def apply(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "workspace_created":
            if isinstance(root := event.get("root"), str) and Path(root).is_absolute():
                self._execution_root = Path(root)
            return
        if kind not in _DELIVERY_BOUNDARIES and kind not in ("checks_invalidated", "checks_result", "worker_artifact_written"):
            return
        worker = event.get("worker_id")
        if not isinstance(worker, str):
            return
        current, waiting = self._rounds.get(worker, (1, False))
        number = event.get("delivery", current)
        if type(number) is not int or number < current:
            return
        if kind in _DELIVERY_BOUNDARIES:
            self._rounds[worker] = (number, kind in WORKER_PENDING_EVENTS)
        elif number != current or waiting:
            return
        key = (worker, number)
        # A model retry may start again in this delivery. Explicit resume resets proof.
        if kind == "worker_resumed":
            self._checks.pop(key, None)
        elif kind in ("checks_result", "checks_invalidated"):
            self._checks[key] = event
        elif kind == "worker_artifact_written" and isinstance(event.get("path"), str):
            self._attachments.setdefault(key, {})[event["path"]] = event.get("sha256")

    def current_check_state(self, worker: str, number: int) -> dict | None:
        event = self.check_event(worker, number)
        state = event.get("receipt")
        return state if event.get("passed") is True and isinstance(state, dict) else None

    def check_event(self, worker: str, number: int) -> dict:
        return self._checks.get((worker, number), {})

    def result(self, view: WorkerEventView, run_dir: Path) -> dict:
        report = view.latest_report(root_only=True) or {}
        files: dict = {}
        checks: list[dict] = []
        handoffs: list[dict] = []
        manifests: list[dict] = []
        published_hashes = {}
        root = view.current_root() or {}
        for worker, row in view.workers.items():
            number = row["delivery"]
            key = (worker, number)
            current = row["report"] or {}
            current = current if row["report_order"] >= view.phase_start else {}
            check = self._checks.get(key, {})
            signature = current
            if not current and check.get("passed") is True and row["report"]:
                # The owner's existing receipt may survive a coordinator restart.
                # Never republish a prior phase's artifacts or root verdict here.
                card = ((row["created"] or {}).get("dispatch_preflight") or {}).get("work_id")
                if (row["report"].get("verdict") == "PASS" and view.board.owners.get(card) == worker
                        and view.board.is_merged(card, view.workers)):
                    signature = row["report"]
            status, receipt = _project_check(signature, check, number)
            if status:
                display_checks = [c.get("name") or c.get("script") for c in receipt["checks"] or [] if isinstance(c, dict)]
                if status == "failed":
                    display_checks = _notes(check, "failed_checks") or _notes(check, "check_names") or display_checks
                checks.append({"worker": worker, "number": number, "status": status, "at": check.get("ts"),
                               "names": [name for name in display_checks if isinstance(name, str)],
                               **({"unresolved":_notes(current,"unresolved",3)} if status in ("failed","invalidated") else {}),
                               "baseline": receipt["baseline"], "files": receipt["candidate_files"] or {}})
            # Downloads remain pinned to the bytes that were explicitly signed,
            # including when a newer check has made that signature historical.
            published = current.get("check_receipt")
            candidates = published.get("candidate_files") if isinstance(published, dict) else None
            if isinstance(candidates, dict):
                for path, digest in candidates.items():
                    location = _locate(run_dir, row, path, self._execution_root)
                    if location:
                        published_hashes[location] = digest
            handoff = ((row["created"] or {}).get("dispatch_preflight") or {}).get("check_receipt")
            matched = False
            if isinstance(handoff, dict):
                source = view.workers.get(handoff.get("worker_id") or "", {})
                source_report = source.get("report") or {}
                source_check = self._checks.get((source.get("id"), source.get("delivery")), {})
                source_status, proof = _project_check(source_report, source_check, source.get("delivery", 1))
                matched = (source.get("status") == "done" and source.get("delivery") == handoff.get("delivery")
                           and source_report.get("verdict") == "PASS" and source_status == "signed"
                           and receipt_fields(handoff) == proof)
                handoffs.append({"from": handoff.get("worker_id"), "to": worker, "number": handoff.get("delivery"),
                                 "matched": matched, "baseline": handoff.get("baseline"), "at": row["created"].get("ts")})
            paths = dict.fromkeys(p for p in current.get("artifacts", []) if isinstance(p, str) and p)
            paths.update(self._attachments.get(key, {}))
            for path, sha in paths.items():
                location = _locate(run_dir, row, path, self._execution_root)
                entry = files.setdefault(location or (worker, path),
                                         {"path": path, "location": location, "sha256": sha, "workers": []})
                entry["workers"].append(worker)
                if sha:
                    entry["sha256"] = sha
                if (location and path.endswith(".json") and isinstance(handoff, dict)
                        and path in (current.get("artifacts") or [])):
                    target = delivery_file(run_dir, location)
                    try:
                        if target and target.stat().st_size <= 4 * 1024 * 1024:
                            payload = target.read_bytes()
                            if matching_manifest(payload, handoff):
                                entry["sha256"] = sha256(payload).hexdigest()
                                if matched:
                                    manifests.append({"path": path, "location": location, "worker": worker,
                                                      "files": handoff["candidate_files"], "baseline": handoff["baseline"]})
                    except (OSError, ValueError, UnicodeError):
                        pass
        for location, digest in published_hashes.items():
            if location in files and not files[location]["sha256"]:
                files[location]["sha256"] = digest
        return {"root": root.get("id"), "summary": report.get("summary"), "verdict": report.get("verdict"),
                **{k:_notes(report,k) for k in ("unresolved","decisions","evidence") if report.get(k)},
                "checks": checks, "handoffs": handoffs, "files": list(files.values()), "manifests": manifests}
