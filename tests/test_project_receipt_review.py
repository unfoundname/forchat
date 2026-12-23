import hashlib
import json
import os
from pathlib import Path

import pytest

from forchat.heavy_browser import bind_candidate_browser
from forchat.heavy_browser_binding import review_location, review_page_scope
from forchat.frontend_candidate import plan_fingerprint
from forchat.isolation import workspace_scope
from forchat.project_receipt_review import original_reviewer
from forchat.tools.verify_frontend_candidate import verify_frontend_candidate


def test_heavy_browser_tools_redirect_the_archive_address_before_navigation():
    seen = []

    def live_preview(raw):
        seen.append(raw)
        return "preview"

    tools = bind_candidate_browser({"page_text": (None, live_preview), "layout_diff": (None, live_preview)})
    page_text = tools["page_text"][1]
    target = "https://candidate.invalid/?mock=1#/favorites"
    assert "verify_frontend_candidate" in page_text(json.dumps({"url": target}))
    assert "verify_frontend_candidate" in tools["layout_diff"][1](json.dumps({"candidate": target}))
    assert not seen
    assert page_text(json.dumps({"url": "http://127.0.0.1:4173/#/favorites"})) == "preview"
    assert len(seen) == 1


def test_read_only_receipt_through_real_registry(tmp_path, monkeypatch):
    name = "artifacts/native-ipc-123456789abc-12345678/receipt.json"
    file = tmp_path / name
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({"coverage":"native_ipc","file":name,"checks":[],"passed":True}))
    def unexpected(*args, **kwargs):
        raise AssertionError("attempted to execute the candidate")
    monkeypatch.setattr("forchat.frontend_candidate.verify", unexpected)
    invoke = bind_candidate_browser({"verify_frontend_candidate":(None,None)}, tmp_path, tmp_path,
                                    receipt_only=name)["verify_frontend_candidate"][1]
    assert json.loads(invoke(json.dumps({"receipt":name})))["passed"]
    for params in ({},{"native_ipc":True},{"rerun_reason":"retry"},{"receipt":"different"},
                   {"case_id": "invoke one"}, {"screenshot_case": "one"}, {"probe": {"base_case_id": "one"}},
                   {"probe": {"base_case_id": "one", "receipt": name}},
                   {"receipt": name, "screenshot_case": "one"}):
        assert "只读" in invoke(json.dumps(params))


def test_implicit_case_and_screenshot_use_only_latest_matching_bound_receipt(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    run = tmp_path / "run"
    bindings = run / "browser-bindings"
    bindings.mkdir(parents=True)
    commit = "a" * 40
    plan = {"cases": [{"id": "open"}]}
    binding = {"commit": commit, "checkout": ".", "plan": plan, "coverage": "declared_suite"}
    current_binding = bindings / "worker-1.json"
    current_binding.write_text(json.dumps(binding))
    png = b"\x89PNG\r\n\x1a\nknown original frame"
    witness = {"id": "open", "passed": True, "screenshot": "01.png",
               "image_sha256": hashlib.sha256(png).hexdigest()}

    def save(number, **changes):
        name = f"artifacts/candidate-{commit[:12]}-{number:08x}/receipt.json"
        target = run / name
        target.parent.mkdir(parents=True)
        data = {"file": name, "commit": commit, "checkout": ".", "coverage": "declared_suite",
                "plan_sha256": plan_fingerprint(plan), "verifier_build": "pinned-build",
                "checks": [dict(witness, steps=[{"label": f"receipt {number}", "value": True}])]}
        target.write_text(json.dumps({**data, **changes}))
        os.utime(target, (timestamp := 1700000000 + number, timestamp))
        (target.parent / "01.png").write_bytes(png)
        return name

    earlier = save(1)
    current = save(2)
    save(3, checkout=".worktrees/foreign")
    save(4, coverage="entry_smoke")
    save(5, page_owner="owner:another-page")
    save(6, plan_sha256="another-plan")
    save(7, verifier_build="another-build")
    save(8, commit=commit[:12] + "b" * 28)
    corrupt = run / save(9)
    corrupt.write_text("not a receipt")
    saved_receipts = set(run.glob("artifacts/*/receipt.json"))

    def unexpected(*args, **kwargs):
        raise AssertionError("read back attempted a new verification")

    monkeypatch.setattr("forchat.frontend_candidate.verify", unexpected)
    monkeypatch.setattr("forchat.frontend_candidate.verifier_build", lambda: "pinned-build")
    invoke = bind_candidate_browser({"verify_frontend_candidate": (None, None)}, root, run)["verify_frontend_candidate"][1]
    token = review_location.set(("worker", 1, "."))
    try:
        with workspace_scope(root):
            result = json.loads(invoke(json.dumps({"case_id": "open"})))
            assert result["file"] == current
            assert result["case"]["steps"][0]["label"] == "receipt 2"
            screenshot = invoke(json.dumps({"screenshot_case": "open"}))
            assert Path(screenshot.removeprefix("@@IMAGE:").removesuffix("@@")).read_bytes() == png
            combined = invoke(json.dumps({"case_id": "open", "screenshot_case": "open"}))
            details, attached = combined.split("\n", 1)
            assert json.loads(details) == result
            assert attached == screenshot
            assert "同一断言编号" in invoke(json.dumps({"case_id": "open", "screenshot_case": "elsewhere"}))
            explicit = json.loads(invoke(json.dumps({"receipt": earlier, "case_id": "open"})))
            assert explicit["file"] == earlier
            assert "没有这个断言" in invoke(json.dumps({"case_id": "unrecorded-case"}))
            current_binding.unlink()
            assert "没有本实例" in invoke(json.dumps({"case_id": "open"}))
    finally:
        review_location.reset(token)
    assert not current_binding.exists()
    assert set(run.glob("artifacts/*/receipt.json")) == saved_receipts


@pytest.mark.parametrize("bound", [True, False])
def test_page_probe_runs_against_the_bound_commit_and_has_its_own_receipt(tmp_path, monkeypatch, bound):
    root = tmp_path / "checkout"
    root.mkdir()
    run = tmp_path / "run"
    bindings = run / "browser-bindings"
    run.mkdir()
    sha = "b" * 40
    owner = "owner:page-history"
    base = {"id": "history", "route": "#/history", "query": "mock=1", "ready": "main", "owners": [owner],
            "expected": "shows history", "steps": [{"type": "evaluate", "js": "() => true", "assert": True}]}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [base]}
    binding = {"commit": sha, "checkout": ".", "plan": plan, "coverage": "page_scope", "page_owner": owner}
    if bound:
        bindings.mkdir()
        (bindings / "reviewer-1.json").write_text(json.dumps(binding), encoding="utf8")
    else:
        (run / "frontend-acceptance.json").write_text(json.dumps(plan), encoding="utf8")
        monkeypatch.setattr("forchat.heavy_browser_binding.query", lambda *args: sha)
    name = f"artifacts/probe-{sha[:12]}-00000001/receipt.json"
    path = run / name
    seen = []
    png = b"\x89PNG\r\n\x1a\nprobe frame"

    def execute(tree, run_dir, effective, build, **options):
        assert tree == root and run_dir == run
        assert options == {"ref": sha, "coverage": "supplemental", "repository_root": root,
                           "page_owner": owner, "probe_only": True}
        case, = effective["cases"]
        assert case["id"] == base["id"] and case["route"] == base["route"] and case["query"] == base["query"]
        assert case["viewport"] == [900, 640]
        assert case["steps"][0]["selector"] == "button"
        seen.append(case)
        path.parent.mkdir(parents=True)
        (path.parent / "01.png").write_bytes(png)
        receipt = {"file": name, "commit": sha, "coverage": "supplemental", "page_owner": owner, "passed": True,
                   "checkout": ".", "checks": [{"id": case["id"], "passed": True, "screenshot": "01.png",
                                               "image_sha256": hashlib.sha256(png).hexdigest(),
                                               "steps": [{"type": "click", "label": "button"}]}]}
        path.write_text(json.dumps(receipt))
        return receipt

    monkeypatch.setattr("forchat.frontend_candidate.verify", execute)
    invoke = bind_candidate_browser({"verify_frontend_candidate": (None, None)}, root, run)["verify_frontend_candidate"][1]
    token = review_location.set(("reviewer", 1, "."))
    page = review_page_scope.set((owner, None, True))
    try:
        with workspace_scope(root):
            probe = {"base_case_id": "history", "viewport": [900, 640],
                     "steps": [{"type": "click", "selector": "button"}], "selectors": ["main"]}
            result, image = invoke(json.dumps({"probe": probe})).splitlines()
            observed = json.loads(result)
            assert observed["checks"][0]["steps"][0]["label"] == "button"
            image_path = image.removeprefix("@@IMAGE:").removesuffix("@@")
            assert observed["image_path"] == image_path and Path(image_path).read_bytes() == png
            assert "没有可补读的同范围回执" in invoke(json.dumps({"case_id": "history"}))
            explicit = json.loads(invoke(json.dumps({"receipt": name, "case_id": "history"})))
            assert explicit["file"] == name
            assert "冻结范围内" in invoke(json.dumps({"probe": {**probe, "base_case_id": "different"}}))
            assert len(seen) == 1
            assert bindings.exists() is bound
    finally:
        review_page_scope.reset(page)
        review_location.reset(token)


def test_new_page_reviewer_can_read_existing_same_candidate_without_signing_it(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    run = tmp_path / "run"
    run.mkdir()
    commit = "b" * 40
    owner = "owner:page-history"
    case = {"id": "history", "route": "#/history", "ready": "main", "owners": [owner],
            "expected": "shows history", "steps": [{"type": "evaluate", "js": "() => true", "assert": True}]}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [case]}
    (run / "frontend-acceptance.json").write_text(json.dumps(plan), encoding="utf8")
    name = f"artifacts/candidate-{commit[:12]}-00000001/receipt.json"
    receipt = run / name
    receipt.parent.mkdir(parents=True)
    png = b"\x89PNG\r\n\x1a\nknown page-author frame"
    data = {"file": name, "commit": commit, "checkout": ".", "coverage": "page_scope", "page_owner": owner,
            "plan_sha256": plan_fingerprint(plan), "verifier_build": "pinned-build", "checks": [
                {"id": "history", "passed": True, "screenshot": "01.png", "image_sha256": hashlib.sha256(png).hexdigest()}]}
    receipt.write_text(json.dumps(data), encoding="utf8")
    (receipt.parent / "01.png").write_bytes(png)

    def no_verification(*args, **kwargs):
        raise AssertionError("reading evidence must not execute or sign off a candidate")

    monkeypatch.setattr("forchat.frontend_candidate.verify", no_verification)
    monkeypatch.setattr("forchat.frontend_candidate.verifier_build", lambda: "pinned-build")
    monkeypatch.setattr("forchat.heavy_browser_binding.query", lambda *args: commit)
    invoke = bind_candidate_browser({"verify_frontend_candidate": (None, None)}, root, run)["verify_frontend_candidate"][1]
    location = review_location.set(("new-reviewer", 2, "."))
    scope = review_page_scope.set((owner, commit, True))
    try:
        with workspace_scope(root):
            request = json.dumps({"case_id": "history", "screenshot_case": "history"})
            observation, frame = invoke(request).splitlines()
            assert json.loads(observation)["file"] == name
            assert Path(frame.removeprefix("@@IMAGE:").removesuffix("@@")).read_bytes() == png
            for field, wrong in [("checkout", ".worktrees/other"), ("commit", "c" * 40),
                                 ("page_owner", "owner:page-other"), ("verifier_build", "older-build"),
                                 ("plan_sha256", "unrelated-plan"), ("coverage", "supplemental")]:
                receipt.write_text(json.dumps({**data, field: wrong}), encoding="utf8")
                assert "没有可补读的同范围回执" in invoke(request)
    finally:
        review_location.reset(location)
        review_page_scope.reset(scope)
    assert not (run / "browser-bindings").exists()


def test_missing_workspace_file_points_to_existing_receipt_tool(tmp_path):
    from forchat.isolation import workspace_scope
    from forchat.tools.read import read

    name = "artifacts/candidate-123456789abc-12345678/receipt.json"
    tree = tmp_path / "workspace"
    tree.mkdir()
    tools = bind_candidate_browser({
        "read": (None, lambda raw: read(**json.loads(raw))),
        "verify_frontend_candidate": (None, None),
    }, tree, tmp_path)
    invoke = tools["read"][1]
    with workspace_scope(tree):
        for path in (name, f".worktrees/local/../../{name}", str(tree / name)):
            response = invoke(json.dumps({"path": path}))
            assert f'verify_frontend_candidate({{"receipt": "{name}"}})' in response
        assert "verify_frontend_candidate" not in invoke(json.dumps({"path": "missing.txt"}))
        (tree / name).parent.mkdir(parents=True)
        (tree / name).write_text("real workspace file", encoding="utf8")
        assert "real workspace file" in invoke(json.dumps({"path": name}))


def test_probe_can_reference_its_formal_receipt_but_rejects_other_candidates(tmp_path, monkeypatch):
    from forchat.frontend_candidate import bound_receipt_identity

    root = tmp_path / "workspace"
    root.mkdir()
    run = tmp_path / "run"
    bindings = run / "browser-bindings"
    bindings.mkdir(parents=True)
    owner = "owner:page-calls"
    case = {"id": "details", "route": "#/calls", "ready": "main", "owners": [owner]}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [case]}
    sha = "a" * 40
    binding = {"commit": sha, "checkout": ".", "coverage": "page_scope", "page_owner": owner, "plan": plan}
    (bindings / "reviewer-1.json").write_text(json.dumps(binding), encoding="utf8")
    name = "artifacts/candidate-aaaaaaaaaaaa-aaaabbbb/receipt.json"
    path = run / name
    path.parent.mkdir(parents=True)
    original = {"file": name, **bound_receipt_identity(binding, "current-build")}
    path.write_text(json.dumps({**original, "commit": "b" * 40}), encoding="utf8")
    calls = []

    def execute(*args, **options):
        calls.append(options)
        return {"commit": sha, "file": "probe receipt", "coverage": "supplemental", "passed": True, "checks": []}

    monkeypatch.setattr("forchat.frontend_candidate.verify", execute)
    monkeypatch.setattr("forchat.frontend_candidate.verifier_build", lambda: "current-build")
    invoke = bind_candidate_browser({"verify_frontend_candidate": (None, None)}, root, run)["verify_frontend_candidate"][1]
    location = review_location.set(("reviewer", 1, "."))
    scope = review_page_scope.set((owner, sha, True))
    args = {"probe": {"base_case_id": "details"}, "receipt": name, "rerun_reason": " 再量一次 " }
    nested = {"probe": {"base_case_id": "details", "receipt": name}, "rerun_reason": args["rerun_reason"]}
    try:
        assert "不一致" in invoke(json.dumps(args))
        assert "不一致" in invoke(json.dumps(nested))
        assert not calls
        path.write_text(json.dumps(original), encoding="utf8")
        assert "不一致" in invoke(json.dumps({**nested, "receipt": name.replace("aaaabbbb", "deadbeef")}))
        for invalid in (None, "", "../receipt.json"):
            assert "probe.receipt" in invoke(json.dumps({"probe": {**nested["probe"], "receipt": invalid}}))
        assert not calls
        assert json.loads(invoke(json.dumps(args)))["coverage"] == "supplemental"
        assert json.loads(invoke(json.dumps(nested)))["coverage"] == "supplemental"
        assert json.loads(invoke(json.dumps({**nested, "receipt": name})))["coverage"] == "supplemental"
        path.write_text(json.dumps({**original, "page_owner": "owner:page-history"}), encoding="utf8")
        assert "不一致" in invoke(json.dumps(nested))
        assert len(calls) == 3 and calls[0]["ref"] == sha
        assert calls[0] == calls[1] == calls[2]
        assert calls[0]["rerun_reason"] == "再量一次" and calls[0]["probe_only"] is True
    finally:
        review_location.reset(location)
        review_page_scope.reset(scope)


def test_original_reviewer_comes_from_issuance():
    name = "artifacts/native-ipc-123456789abc-12345678/receipt.json"
    events = [{"type":"worker_created","worker_id":"lead"},
              {"type":"worker_created","worker_id":"owner","parent":"lead"}]
    for worker, args in (("other",{"receipt":name}),("owner",{"native_ipc":True})):
        common = {"worker_id":worker,"tool":"verify_frontend_candidate","tool_call_id":"1"}
        events.extend([{**common,"type":"tool_call","arguments":str(args)},
                       {**common,"type":"tool_result","result":json.dumps({"file":name})}])
    owner, lead = original_reviewer(events, name)
    assert (owner["worker_id"], lead["worker_id"]) == ("owner","lead")
