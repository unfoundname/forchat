"""Reconstruct the coordinator's command grants and receipts from the event stream."""

from pathlib import Path

from ...check_specs import check_key
from ...command_result import delivery_succeeded
from ...node_check_entries import NPM_INSTALL, locked_install, suite_inputs
from ..command_scope import parse_command_scope
from .delivery_records import INTEGRATION_EVENTS, next_integration_tip


def _checkable(argv):
    """Only exact, direct project entry points can also be a formal check."""
    if argv[:2] == ("node", "--test"):
        return bool(suite_inputs(list(argv)))
    if argv == ("npm", "test"):
        return True
    if len(argv) == 3 and argv[0] in ("npm", "pnpm") and argv[1] == "run":
        return True
    if len(argv) < 2:
        return False
    script = Path(argv[1])
    if argv[0] == "python":
        return script.suffix == ".py"
    # A bare test script cannot attest an invocation through a test runner.
    return (
        argv[0] == "node"
        and script.suffix in (".js", ".mjs", ".cjs")
        and not script.stem.endswith((".test", ".spec"))
    )


def check_commands(checks):
    for item in checks:
        key = check_key(item)
        if not key or key[1] != ".":
            continue
        script, _, args = key
        if script == "package.json" and args == ("test",):
            yield ("npm", "test")
        elif script == "package.json" and args and args[0] in ("npm", "pnpm", "node") and _checkable(args):
            yield args
        else:
            argv = ("python" if script.endswith(".py") else "node", script, *args)
            if _checkable(argv):
                yield argv


def _argv(item):
    return tuple(item["command"] if isinstance(item, dict) else item)


def _update_offers(previous, current):
    """A supplemental report cannot silently withdraw a previously merged command."""
    if not previous:
        return current
    # The caller supplies offers from exactly one owner. An amended list for
    # the same producer is additive unless another command takes an output.
    current = list(current)
    index = {
        _argv(item): i
        for i, item in enumerate(current)
        if isinstance(item, dict) and item.get("outputs") and not item.get("reuse_outputs")
    }
    renewed = {_argv(item) for item in current}
    named = [item for item in current if isinstance(item, dict)]
    replacements = {name for item in named for name in item.get("outputs", ())}
    previews = {item["preview"]["name"] for item in named if item.get("preview")}
    remaining = []
    for item in previous:
        if isinstance(item, dict) and item.get("outputs"):
            key = _argv(item)
            if key in index and not item.get("reuse_outputs"):
                new = current[index[key]]
                keep = (p for p in item["outputs"] if p not in replacements)
                outputs = list(dict.fromkeys([*new["outputs"], *keep]))
                inputs = sorted(set(item.get("inputs", ())) | set(new.get("inputs", ())))
                current[index[key]] = {**new, "outputs": outputs, **({"inputs": inputs} if inputs else {})}
            elif item.get("reuse_outputs") or not set(item["outputs"]) <= replacements:
                remaining.append(item)
        elif _argv(item) not in renewed:
            if not isinstance(item, dict) or item.get("preview", {}).get("name") not in previews:
                remaining.append(item)
    return [*remaining, *current]


def _history(runtime, worker, owners):
    """An offer becomes executable on merge. A later draft cannot grant new commands."""
    # A verification-only child can return an entry already in the starting
    # checkout. It still has to pass at that exact commit before it is offered.
    commit = worker.dispatch_preflight["integration_base"]
    merged = {commit}
    reports: dict[tuple[str, int, str], list[dict]] = {}
    accepted: dict[str, list[dict]] = {}
    results: dict = {}
    generation, started = 0, {}
    for event in runtime.log.iter_events():
        if event["type"] == "report" and event.get("worker_id") in owners:
            report = event["report"]
            if report.get("verdict") == "PASS" and report.get("source_commit"):
                reports[event["worker_id"], event.get("delivery", 1), report["source_commit"]] = report.get(
                    "delivery_commands", []
                )
        if event.get("worker_id") != worker.id:
            continue
        if event["type"] == "background_started" and event.get("job_id"):
            started[event["job_id"]] = generation
        if (event["type"] == "slice_reconciled" and event.get("decision") == "integrated"
                and event.get("target") == commit and event.get("owner") in owners and event.get("head")):
            # A later PASS may be an exact ancestor of an already recorded
            # merge. The caller still requires the current owner's PASS and head.
            merged.add(event["head"])
        if event["type"] in INTEGRATION_EVENTS:
            if event["type"] == "slice_merged":
                merged.add(event["head"])
                key = event["owner"], event.get("owner_delivery", 1), event["head"]
                if key in reports:
                    accepted[event["owner"]] = _update_offers(accepted.get(event["owner"], ()), reports[key])
            commit = next_integration_tip(commit, event)
            if not commit:
                # A missing transition cannot be repaired by running the same
                # commands at a different revision. Do not offer them in a loop.
                return None, set(), {}, {}
            merged.add(commit)
            # Only a verified record written by the build itself leaves the package
            # and lock files untouched. Never carry checks or a failed installation.
            if (
                event["type"] == "delivery_record_verified"
                and event.get("delivery") == worker.delivery
                and (runtime.workspace.root / "node_modules").is_dir()
            ):
                results = {
                    cmd: proof
                    for cmd, proof in results.items()
                    if locked_install(cmd)
                    and proof
                    and delivery_succeeded(proof)
                    and not proof.get("outputs")
                }
            else:
                results.clear()
            if event.get("delivery") == worker.delivery:
                for proof in event.get("retained_builds", []):
                    if proof.get("commit") == event.get("previous") and (
                        proof.get("outputs") or proof.get("setup_marker")
                    ):
                        results[tuple(proof["argv"])] = proof
        elif event["type"] == "tool_result" and (receipt := event.get("delivery_command")):
            argv = tuple(receipt["argv"])
            if event.get("delivery") != worker.delivery:
                continue
            if locked_install(argv):
                # A clean install may remove native binaries, even if it fails.
                # A previous build's dist files can still have identical bytes.
                results.clear()
                generation += 1
            elif started.get(event.get("job_id"), generation) != generation:
                continue
            if receipt["commit"] == commit:
                if receipt.get("project_outputs") and event.get("passed"):
                    offer = {"command": list(argv), "outputs": receipt["project_outputs"]}
                    if receipt.get("inputs"):
                        offer["inputs"] = list(receipt["inputs"])
                    # Only an explicitly observed, successful execution at this revision can
                    # supersede the same producer's declaration. Do not rewrite old receipts.
                    older = [c for c in accepted.get(worker.id, ()) if _argv(c) != argv]
                    accepted[worker.id] = [*older, offer]
                results[argv] = receipt if event.get("passed") else None
        elif (
            event["type"] in ("checks_result", "checks_invalidated")
            and event.get("delivery") == worker.delivery
        ):
            results = {key: row for key, row in results.items() if not (row and row.get("scoped_check"))}
            if event["type"] == "checks_result" and event.get("passed") and (proof := event.get("receipt")):
                candidates = proof.get("candidate_files") or {}
                for argv in check_commands(proof.get("checks", [])):
                    previous = (results.get(argv) or {}).get("outputs", {})
                    # Never mask a failed command or partially replace a group
                    # of outputs. A newer exact check can refresh the whole set.
                    if argv not in results or (
                        previous.keys() <= candidates.keys() and not previous.items() <= candidates.items()
                    ):
                        results[argv] = {"scoped_check": True, "candidates": candidates}
    return commit, merged, accepted, results


def merged_commands(commands):
    """If both npm ci variants were offered, keep the quieter one with the promised files."""
    if any(_argv(item) == NPM_INSTALL for item in commands):
        commands = [
            item
            if _argv(item) != NPM_INSTALL[:2]
            else {**item, "command": list(NPM_INSTALL)}
            if isinstance(item, dict)
            else list(NPM_INSTALL)
            for item in commands
        ]
    offers = parse_command_scope(commands, merged_offers=True)
    return tuple(sorted(offers, key=lambda entry: not locked_install(entry.argv)))
