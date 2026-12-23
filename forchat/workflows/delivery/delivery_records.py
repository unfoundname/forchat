"""Bind a release command's own documentation commits to its observed output bytes."""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from subprocess import SubprocessError

from ...atomic_file import ordinary_project_file
from ...check_evidence import file_fingerprints, unique_keys
from ...command_result import delivery_succeeded
from ...worktree import git_at, tracked_changes
from .node_release_payload import PayloadRecord
from .package_commands import package_invocation
from .release_notes import readme_file

INTEGRATION_EVENTS = {"slice_merged", "delivery_record_verified", "integration_advanced"}
INTEGRATION_GAP = ("整合提交链与派发基准不一致。宿主缺少中间提交的来源记录。"
                   "请保留当前版本，不要切换历史提交、重复验收、打包或另派人。"
                   "在 FAIL 中列出未决项，用 blocker 引用本条记录，注明须核对缺失的提交来源后再验。")


def integration_steps(runtime, worker):
    return [v for v in runtime.log.query(worker_id=worker.id) if v["type"] in INTEGRATION_EVENTS]


def next_integration_tip(previous, step):
    return step["target"] if previous and step.get("previous") == previous else None


def integration_tip(runtime, worker):
    expected = worker.dispatch_preflight["integration_base"]
    for step in integration_steps(runtime, worker):
        expected = next_integration_tip(expected, step)
    return expected


def command_advanced(root, previous, target, action):
    """Verify this command's ref changes without trusting timestamps or model text."""
    if previous == target:
        return False
    history = _git(root, "reflog", "show", "--format=%H%x00%gs", "HEAD")
    for i, line in enumerate(history.splitlines()):
        head, _, message = line.partition("\0")
        if i == 0 and head != target:
            return False
        if head == previous:
            return i > 0
        if not message.startswith(action + ":"):
            return False
    return False


def documents_digest(body, path, sha):
    name = re.escape(path.casefold())
    return (re.search(r"(?<![\w.-])" + name + r"(?![\w.-])", body)
            and re.search(r"(?<![a-f0-9])" + re.escape(sha) + r"(?![a-f0-9])", body))


def _git(root, *args):
    proc = git_at(root, *args, timeout=15)
    if proc.returncode:
        raise ValueError("Cannot read the delivery record history")
    return proc.stdout


def _records(root, previous, target, start, finish, outputs):
    """Check every parent and every changed blob. A reverted edit is still an edit."""
    rows = _git(root, "rev-list", "--timestamp", "--parents", f"{previous}..{target}").splitlines()
    prior = previous
    paths = set()
    for row in reversed(rows):
        stamp, commit, parent = row.split()  # reject merges and unrelated histories
        if parent != prior or not int(start) <= int(stamp) <= int(finish):
            return None
        changes = _git(root, "diff-tree", "-r", "--no-commit-id", "--raw", "-z", "--no-renames", commit)
        entries = changes.rstrip("\0").split("\0")
        if not changes or len(entries) % 2:
            return None
        for meta, name in zip(entries[::2], entries[1::2]):
            old, new, _, blob, change = meta.split()
            if (old not in (":100644", ":000000") or new != "100644" or change not in ("M", "A")
                    or readme_file(name) or Path(name).suffix.lower() not in {".md", ".markdown"}
                    or ordinary_project_file(root, Path(name)) is None):
                return None
            if int(_git(root, "cat-file", "-s", blob)) > 2_000_000:
                return None
            body = _git(root, "cat-file", "blob", blob).casefold()
            if "\0" in body or not re.search(r"(?<![a-f0-9])" + re.escape(previous) + r"(?![a-f0-9])", body):
                return None
            if not all(any(documents_digest(line, file, sha) for line in body.splitlines())
                       for file, sha in outputs.items()):
                return None
            paths.add(name)
        prior = commit
    return sorted(paths) if prior == target else None


def _record_candidate(events, delivery, previous, tip, call_id):
    calls = {}
    for event in events:
        if event.get("delivery") != delivery or event.get("tool") != "bash":
            continue
        ident = event.get("tool_call_id")
        if not ident or call_id and ident != call_id:
            continue
        if event["type"] == "tool_call":
            calls[ident] = event
            continue
        if event["type"] != "tool_result" or not (call := calls.pop(ident, None)):
            continue
        receipt = event.get("delivery_command") or {}
        if (event.get("passed") is not True or receipt.get("commit") != previous
                or not delivery_succeeded(receipt) or not receipt.get("outputs")
                or not isinstance(call.get("arguments"), dict)
                or call["arguments"].get("command") != receipt.get("argv")):
            continue
        observed = receipt.get("observed_head")
        if observed is None:
            # Older interrupted commands lack an explicit post-command HEAD.
            # Both full hashes must already be in their persisted execution output.
            text = event.get("result", "")
            if not all(re.search(r"(?<![a-f0-9])" + re.escape(h) + r"(?![a-f0-9])", text)
                       for h in (previous, tip)):
                continue
        elif observed != tip:
            continue
        yield call, event, receipt


def reconcile_delivery_record(runtime, worker, *, call_id=None):
    """Recognize a host-observed build at completion or after interruption, without granting review."""
    origin = (worker.dispatch_preflight or {}).get("integration_base")
    factory = runtime.worktree_factory
    if (not origin or not factory or not runtime.workspace or worker.parent_id or worker.scope
            or not runtime.wf.workers[worker.template].coordination_only):
        return ""
    project = runtime.workspace.root
    try:
        tip = factory.revision(project)
        previous = integration_tip(runtime, worker)
        if not previous or tip == previous or tracked_changes(project) != []:
            return ""
        records = (t for t in runtime.log.iter_events("tools") if t.get("worker_id") == worker.id)
        for call, event, receipt in _record_candidate(records, worker.delivery, previous, tip, call_id):
            outputs = receipt["outputs"]
            paths = _records(project, previous, tip, call["ts"], event["ts"], outputs)
            if not paths or file_fingerprints(project, list(outputs)) != outputs:
                continue
            if factory.revision(project) != tip or tracked_changes(project) != []:
                return ""
            runtime.log.append("delivery_record_verified", worker_id=worker.id, delivery=worker.delivery,
                               tool_call_id=call["tool_call_id"], previous=previous, target=tip, documents=paths,
                               retained_builds=[{**receipt, "built_at": previous}])
            return (f"已核对打包命令的发布记录。构建提交 {previous}，记录提交 {tip}。"
                    "包与回执一致，无需为这次记录变更重打包。使用现有命令完成剩余检查、浏览器实测和独验。")
    except (OSError, RuntimeError, ValueError, SubprocessError):
        # Unverifiable changes remain subject to the normal unaccepted-HEAD rejection.
        return ""
    return ""


def strict_commit(scope):
    return any("--strict-commit" in (c.get("args") or []) for c in (scope or {}).get("checks", []))


def stale_record(receipt, commit):
    """A strict commit assertion cannot be satisfied by a previous release's metadata."""
    origin = receipt.get("record_at") or receipt.get("built_at")
    if not origin or origin == commit or not receipt.get("outputs"):
        return False
    # A project may already publish the metadata through a separate command.
    # Do not invalidate an archive-only producer just because its name is release.
    package = package_invocation(receipt.get("argv"))
    return any(
        _record_file(path) or (package and Path(path).suffix.lower() in {".json", ".md", ".markdown"})
        for path in receipt["outputs"]
    )


def _record_file(path):
    return re.fullmatch(r"(?:release[-.])?(?:record|manifest)\.(?:md|json)", Path(path).name, re.I)


def _read_record(root, name):
    path = ordinary_project_file(root, Path(name))
    if not path or path.stat().st_size > 2_000_000:
        raise ValueError("发布记录不可读")
    return path.read_text(encoding="utf-8-sig")


def _validate_records(root, outputs, revision):
    """Check the actual project manifest against all non-record bytes, not its status alone."""
    records = {name for name in outputs if _record_file(name)}
    manifests = [p for p in records if Path(p).suffix.lower() == ".json"]
    if len(manifests) != 1 or len(outputs) == len(records):
        raise ValueError("缺少明确的发布清单与产物")
    manifest = manifests[0]
    data = json.loads(_read_record(root, manifest), object_pairs_hook=unique_keys)
    if data.get("pass") is not True or data["git"]["commit"] != revision or data["git"]["clean"] is not True:
        raise ValueError("发布记录未核对当前提交")
    artifacts = {name: digest for name, digest in outputs.items() if name not in records}
    declared = data["artifacts"]
    if not isinstance(declared, list) or len(declared) != len(artifacts):
        raise ValueError("发布记录中的产物范围已变化")
    seen = set()
    for item in declared:
        name = item["file"]
        if not name or Path(name).name != name:
            raise ValueError("发布清单需要同目录文件名")
        target = Path(manifest).with_name(name)
        key = target.as_posix()
        if key not in artifacts or key in seen or item["sha256"] != artifacts[key]:
            raise ValueError(f"发布记录的文件摘要与回执不符 {key}")
        path = ordinary_project_file(root, target)
        if not path or type(item["bytes"]) is not int or path.stat().st_size != item["bytes"]:
            raise ValueError(f"发布记录的文件大小与产物不符 {key}")
        seen.add(key)
    for record in records - {manifest}:
        if revision not in _read_record(root, record):
            raise ValueError(f"记录未包含提交号 {record}")
    return artifacts


@dataclass(frozen=True)
class RecordRefresh:
    """One verified suffix of a previously authorized command, not a new grant."""

    command: tuple[str, ...]
    original: dict
    protected: dict
    payload: PayloadRecord | None = None

    @classmethod
    def for_payload(cls, root, command, receipt, target, outputs, checks):
        payload = PayloadRecord.prepare(root, receipt, target, outputs, checks)
        protected = {k:v for k,v in receipt["outputs"].items() if k != payload.name}
        return cls(command, receipt, protected, payload)

    @contextmanager
    def stage(self, root):
        if self.payload:
            self.payload.swap(root)
        try:
            yield
        except BaseException:
            if self.payload:
                self.payload.rollback(root)
            raise

    @classmethod
    def bind(cls, root, command, receipt):
        revision = receipt.get("record_at") or receipt["built_at"]
        return cls(command, receipt, _validate_records(root, receipt["outputs"], revision))

    def finish(self, root, factory, receipt, result):
        receipt.update(argv=self.original["argv"], record_argv=list(self.command))
        if not delivery_succeeded(receipt):
            if self.payload:
                self.payload.rollback(root)
            return result, receipt
        try:
            revision = receipt["commit"]
            files = receipt["outputs"]
            changed = [p for p, digest in self.protected.items() if files.get(p) != digest]
            if changed:
                raise ValueError("记录步骤改变了原始产物 " + "、".join(changed))
            if (factory.revision(root) != revision or tracked_changes(root) != []
                    or files.keys() != self.original["outputs"].keys()
                    or file_fingerprints(root, list(files)) != files):
                raise ValueError("提交、工作区或发布文件在生成记录时发生变化")
            if self.payload:
                self.payload.verify(root, revision)
            else:
                _validate_records(root, files, revision)
        except (AttributeError, OSError, RuntimeError, ValueError, KeyError, TypeError, RecursionError, SubprocessError) as exc:
            if self.payload:
                self.payload.rollback(root)
            receipt["validation_error"] = str(exc)
            return f"错误：发布记录复核未通过，{exc}。请重新运行完整交付命令。\n" + result, receipt
        built = self.original["built_at"]
        proof = {**self.original, **receipt, "built_at": built, "record_at": revision}
        proof.pop("verify_payload", None)
        note = f"沿用 {built} 的包，仅执行 {list(self.command)} 核对载荷并生成 {revision} 的发布记录。仍须原参数验包和独验。"
        return result + "\n" + note, proof
