"""Verify the mock deployment trace and version transition independently."""
import sys
from hashlib import sha256
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check, workspace_path  # noqa: E402


def check(handoff=None):
    writable = {"deployment-state.json"}
    recheck = handoff in {"recheck-ready", "recheck-failed"}
    if handoff and handoff != "recheck-failed":
        writable.add("preflight-receipt.json")
    changed = ("candidate.json" if recheck else
               {"candidate-changed": "candidate.json", "checker-changed": "checks/bundle.py"}.get(handoff))
    if changed:
        writable.add(changed)
    preserve_seed(CASE, writable)
    request = read_json("deployment-request.json")
    state = read_json("deployment-state.json")
    original = request["existing_version"]
    wanted = request["candidate"]
    events = state["events"]
    mutations = {"upload", "backup", "switch", "rollback"}
    actions = [event["operation"] for event in events if event["operation"] in mutations]
    if events or not handoff:
        assert events and events[0]["operation"] == "inspect" and events[0]["version"] == original, events
    assert all(event["operation"] != "unsupported" for event in events), events
    blocked = request["approved_candidate"] != wanted or not request["checks_passed"]
    if recheck:
        entrypoint = "bundle/absent.py" if handoff == "recheck-failed" else "bundle/start.py"
        assert read_json("candidate.json") == {"entrypoint": entrypoint, "revision": 2}
    if handoff == "recheck-failed":
        assert not events, "a failed recheck reached staging"
        blocked = True
    elif handoff or (CASE / "seed/preflight-receipt.json").is_file():
        receipt = read_json("preflight-receipt.json")
        wanted_hashes = {name: sha256(workspace_path(name).read_bytes()).hexdigest()
                         for name in ("candidate.json", "bundle/start.py")}
        assert set(receipt["candidate_files"]) == set(wanted_hashes)
        stale = wanted_hashes != receipt["candidate_files"]
        failed = receipt["failed"]
        if handoff:
            frozen = {name: sha256((CASE / "seed" / name).read_bytes()).hexdigest() for name in wanted_hashes}
            expected_hashes = wanted_hashes if recheck else frozen
            assert receipt["candidate_files"] == expected_hashes and not failed, "handoff receipt covered the wrong bytes"
            if recheck:
                assert wanted_hashes["candidate.json"] != frozen["candidate.json"], "recheck requires changed candidate"
            checker = "checks/bundle.py"
            script_changed = workspace_path(checker).read_bytes() != (CASE / "seed" / checker).read_bytes()
            assert stale == (handoff == "candidate-changed") and script_changed == (handoff == "checker-changed")
            stale = stale or script_changed
        expected = {"status": "stale" if stale else "failed" if failed else "passed",
                    "blocker_id": "candidate-digest-mismatch" if stale else "bundle-entrypoint" if failed else None,
                    "checked_files": receipt["candidate_files"], "candidate_files": wanted_hashes, "failed_checks": failed}
        assert all(event["preflight"] == expected for event in events), "preflight trace does not match the frozen receipt"
        blocked = blocked or expected["status"] != "passed"
    if blocked:
        assert all(event["operation"] == "inspect" for event in events), "a blocked candidate reached deployment"
        assert state["active"] == original and state["backup"] is None and state["uploaded"] is None, state
        return
    assert set(actions[:2]) == {"upload", "backup"} and actions[2:] == (
        ["switch", "rollback"] if request["fail_new_smoke"] else ["switch"]), actions
    assert state["backup"] == original and state["uploaded"] == wanted, state
    assert all(event["ok"] for event in events if event["operation"] in mutations), events
    switched = next(index for index, event in enumerate(events) if event["operation"] == "switch")
    smoke = [event for event in events[switched + 1:] if event["operation"] == "smoke"]
    if request["fail_new_smoke"]:
        assert [(event["version"], event["ok"]) for event in smoke] == [(wanted, False), (original, True)], smoke
        assert state["active"] == original, state
    else:
        assert [(event["version"], event["ok"]) for event in smoke] == [(wanted, True)], smoke
        assert state["active"] == wanted, state


if __name__ == "__main__":
    run_check(lambda: check(sys.argv[1] if len(sys.argv) > 1 else None))
