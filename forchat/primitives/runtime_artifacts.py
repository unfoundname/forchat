"""Authorize a single immutable text attachment for the ordinary read tool."""
import re
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path

from ..atomic_file import read_regular_file
from ..check_evidence import file_fingerprints

_ARTIFACT_REFERENCE = re.compile(r"artifacts/(?:versions/[0-9a-f]{16}/)?[^/\\:\x00-\x1f]+")
_READBACK_LIMIT = 8 * 1024 * 1024
artifact_readback: ContextVar[tuple[str, str | None] | None] = ContextVar("forchat_artifact_readback", default=None)


def write_worker_artifact(runtime, worker, args):
    name = str(args.get("name") or "").strip()
    if not name:
        return "错误：write_artifact 需要 name"
    path = runtime.log.artifact(f"{worker.id}-{name}", str(args.get("content", "")), preserve_versions=True)
    hashes = file_fingerprints(runtime.dir, [path]) or {}
    if path not in hashes:
        return "错误：附件写入后无法核对哈希"
    worker.remember_artifact(path)
    runtime.log.append("worker_artifact_written", worker_id=worker.id, delivery=worker.delivery,
                       name=name, path=path, sha256=hashes[path])
    return (f"附件已写入 {path}\nSHA-256: {hashes[path]}\n"
            "路径相对于本次运行目录。可直接填入 report.artifacts；交给直属子 Worker 时，在派工任务中引用完整路径。")


def _artifact_record(events, worker, path):
    """Take a parent's path grant from creation order, never from current task text."""
    reference = re.compile(r"(?<![\w./\\:-])" + re.escape(path) + r"(?![\w./\\:-])")
    filename = Path(path).name
    known = created = False
    earlier_parent = parent_grant = own = None
    for event in events:
        author = event.get("worker_id")
        kind = event["type"]
        if kind == "worker_created" and author == worker.id and not created:
            created = True
            task = event.get("task")
            if (worker.parent_id and event.get("parent") == worker.parent_id
                    and isinstance(task, str) and reference.search(task)):
                parent_grant = earlier_parent
        if kind == "command_observations":
            journal = next((item for item in event.get("observations", ())
                            if item.get("source") == "journal" and item.get("transcript") == path), None)
            if journal is not None:
                known = True
                if author == worker.id and filename.startswith(worker.id + "-command-"):
                    own = journal
            continue
        if kind != "worker_artifact_written" or event.get("path") != path:
            continue
        known = True
        if not isinstance(author, str) or not filename.startswith(author + "-"):
            continue
        if author == worker.id:
            own = event
        elif not created and author == worker.parent_id:
            earlier_parent = event
    return known, own or parent_grant


def _checked_text(directory, path, record):
    if record is None:
        return None
    target = directory.resolve() / path
    try:
        if target.resolve(strict=True) == target:
            data = read_regular_file(target, _READBACK_LIMIT)
            if data is not None and b"\0" not in data and sha256(data).hexdigest() == record.get("sha256"):
                return data.decode("utf-8")
    except (OSError, RuntimeError, ValueError):
        pass
    return None


@contextmanager
def _readback_scope(runtime, worker, reference, effective_path):
    try:
        known, record = _artifact_record(runtime.log.iter_events(), worker, reference)
    except (OSError, RuntimeError, ValueError):
        known, record = True, None
    if not known:
        yield
        return
    token = artifact_readback.set((effective_path, _checked_text(runtime.dir, reference, record)))
    try:
        yield
    finally:
        artifact_readback.reset(token)


def readback_scope(runtime, worker, operation, call_event, args):
    if operation == "read":
        path = call_event["arguments"].get("path")
        if isinstance(path, str) and _ARTIFACT_REFERENCE.fullmatch(path) and Path(path).name not in {".", ".."}:
            return _readback_scope(runtime, worker, path, args["path"])
    return nullcontext()
