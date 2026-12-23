"""Recognize a later verification of a specific, incomplete requirement."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError

from ..check_evidence import file_fingerprints
from ..check_specs import relative_check_path
from ..primitives.check_receipt import published_check_receipt_view
from .candidate_verification import verification_run
from .dispatch_paths import registered_slice
from .verification_output import private_evidence
from .workflow_gates import deferred_acceptance


def _available(runtime, child):
    future = runtime._futures.get(child.id)
    return child.id not in runtime._followups and (future is None or future.done())


def _pending(runtime, owner, child, template):
    return (child is not None and child.parent_id == owner.id and child.template == template
            and child.status == "failed" and child.report and child.report.verdict != "PASS"
            and (child.report.artifacts or child.check_scope)
            and (child.dispatch_preflight or {}).get("work_id") and child.report.slice_revision.get("head")
            and _available(runtime, child))


def recheck_targets(runtime, owner, children):
    if verification_run(owner):
        return ()
    targets = [child.id for child in children if _pending(runtime, owner, child, child.template)
               and runtime.wf.workers[child.template].implementation_worktree]
    covered = rechecked_work(runtime, owner) if targets else set()
    return tuple(wid for wid in targets if wid not in covered)


def recheck_request(runtime, owner, template, args):
    """An explicit retry always inherits the old criteria, including any required images."""
    if "recheck_of" not in args:
        return args
    wid = args["recheck_of"]
    child = runtime.workers.get(wid) if isinstance(wid, str) else None
    if child is None or not deferred_acceptance(runtime.wf) or not _pending(runtime, owner, child, template):
        raise ValueError("recheck_of 只能指定本层已结束、留有可复验提交且未通过的实现子项")
    original = child.dispatch_preflight["acceptance_cases"]
    if "acceptance_cases" in args and args["acceptance_cases"] != original:
        raise ValueError("复验须沿用原验收目标，请省略 acceptance_cases")
    return {**args, "acceptance_cases": deepcopy(original)}


def recheck_binding(runtime, owner, template, args):
    if not deferred_acceptance(runtime.wf):
        return None
    cases = args["acceptance_cases"]
    requested = args.get("recheck_of")
    matches = [w for w in list(runtime.workers.values())
               if _pending(runtime, owner, w, template) and (not requested or w.id == requested)
               and w.dispatch_preflight.get("acceptance_cases") == cases]
    if len(matches) != 1:
        if requested:
            raise ValueError("复验对象已变化，请核对最新交付")
        return None
    old, = matches
    return {"worker_id": old.id, "delivery": old.delivery, "work_id": old.dispatch_preflight["work_id"],
            "head": old.report.slice_revision["head"]}


def recheck_key(runtime, owner, link, checkpoint):
    """Identify a review by the submitted delivery and actual target, never by its wording."""
    try:
        factory, project = runtime.worktree_factory, runtime.workspace.root
        path = (owner.dispatch_preflight or {}).get("slice_checkout")
        tree = registered_slice(factory, project, path) if path else project
        target = checkpoint["head"] if checkpoint else factory.revision(tree)
    except (OSError, RuntimeError, SubprocessError) as exc:
        raise ValueError("无法核对复验目标的提交") from exc
    identity = (link["worker_id"], str(link["delivery"]), link["head"], target)
    return "recheck-" + sha256("\0".join(identity).encode()).hexdigest()[:24]


def _local_files(paths, checkout):
    for name in paths:
        if not relative_check_path(name):
            raise ValueError("invalid recheck path")
        item = Path(name)
        if item.is_relative_to(checkout):
            item = item.relative_to(checkout)
        if ".worktrees" in item.parts:
            raise ValueError("foreign recheck path")
        yield name, item.as_posix()


def _validated(runtime, parent, old, verifier, link):
    """Never transfer a verdict based on worker names, checkout presence, or self-report alone."""
    previous = old.dispatch_preflight
    current = verifier.dispatch_preflight
    if (old.id == verifier.id or not _pending(runtime, parent, old, verifier.template)
            or verifier.status != "done" or not _available(runtime, verifier)
            or not verifier.report or verifier.report.verdict != "PASS" or verifier.report.unresolved
            or (link["delivery"], link["work_id"], link["head"]) != (
                old.delivery, previous["work_id"], old.report.slice_revision["head"])
            or not previous.get("acceptance_cases")
            or previous["acceptance_cases"] != current.get("acceptance_cases")):
        return False
    receipt = published_check_receipt_view(verifier)
    if not receipt or not receipt["candidate_files"]:
        return False
    root, factory = runtime.workspace.root, runtime.worktree_factory
    source = registered_slice(factory, root, previous["slice_checkout"])
    tested = registered_slice(factory, root, current["slice_checkout"])
    origin = (parent.dispatch_preflight or {}).get("slice_checkout") or "."
    target = root if origin == "." else registered_slice(factory, root, origin)
    head = verifier.report.source_commit
    if (not head or current.get("origin_checkout") != origin or previous.get("origin_checkout") != origin
            or factory.position(source) != [link["head"], previous["slice_branch"]]
            or factory.position(tested) != [head, current["slice_branch"]]
            or not factory.contains(link["head"], current["slice_base"], tested)
            or not factory.contains(head, factory.revision(target), target)):
        return False
    candidates = receipt["candidate_files"]
    verified = {name: candidates[key] for key, name in _local_files(candidates, current["slice_checkout"])
                if not private_evidence(name)}
    required = {name for _, name in _local_files(old.report.artifacts, previous["slice_checkout"])
                if Path(name).parts[:1] != ("artifacts",) and not private_evidence(name)}
    required.update(name for _, name in _local_files(
        (old.check_scope or {}).get("candidate_files", []), previous["slice_checkout"]) if not private_evidence(name))
    required.update(name for _, name in _local_files(previous.get("outputs", []), previous["slice_checkout"]))
    return bool(required) and required <= verified.keys() and file_fingerprints(target, list(verified)) == verified


def rechecked_work(runtime, parent):
    """History remains intact. A moved branch or a fresh delivery invalidates this link."""
    accepted = set()
    for verifier in list(runtime.workers.values()):
        if verifier.parent_id != parent.id:
            continue
        link = (verifier.dispatch_preflight or {}).get("recheck_of")
        if not link:
            continue
        try:
            old = runtime.workers[link["worker_id"]]
            if _validated(runtime, parent, old, verifier, link):
                accepted.add(old.id)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, SubprocessError):
            continue
    return accepted
