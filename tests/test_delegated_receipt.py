"""Release checks revalidate each scoped review a signing coordinator delegated."""
from copy import deepcopy

import pytest
from test_required_review import follow, report, spawn
from test_required_review import scoped_review as scoped_review

from forchat.primitives import Runtime, WorkflowDef
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks


@pytest.mark.parametrize("mutates", [False, True])
@pytest.mark.parametrize("scoped", [False, True])
def test_release_rechecks_all_delegated_receipts_after_signoff(tmp_path, scoped_review, mutates, scoped):
    workspace, raw, tools = scoped_review
    raw["limits"]["max_concurrent"] = 3
    raw["workers"]["root"]["tools"].append("run_checks")
    raw["workers"]["root"]["require_checks"] = True
    raw["workers"]["reviewer"] = {
        "role": "Sign the release.",
        "tools": ["spawn", "report"], "can_spawn": ["check"],
        "require_delegated_pass": True,
    }
    raw["workers"]["check"] = {"role": "Inspect the assigned file.", "tools": ["run_checks", "report"],
                               "require_checks": True}
    final_script = "from pathlib import Path\n"
    if mutates:
        final_script += "Path('candidate.txt').write_text('updated', encoding='utf-8')\n"
    (workspace.root / "last.py").write_text(final_script, encoding="utf-8")
    (workspace.root / "inspect.py").write_text(
        "from pathlib import Path\nimport sys\nassert Path(sys.argv[1]).read_text() == 'v1'\n",
        encoding="utf-8",
    )

    def inspect(path):
        scope = {"checks": [{"script": "inspect.py", "args": [path]}], "candidate_files": [path]}
        return tool_chunks([("spawn", {"template": "check", "task": "Inspect " + path,
                                      "wait": True, **({"check_scope": scope} if scoped else {})})])

    def signed(path):
        checks = {} if scoped else {"checks": [{"script": "inspect.py", "args": [path]}]}
        return tool_chunks([("run_checks", checks), ("report", {
            "verdict": "PASS", "summary": "The assigned file passed.", "include_check_receipt": scoped,
        })])
    provider = FakeProvider(TemplateResponder({
        "root": [spawn("reviewer"), tool_chunks([("run_checks", {"checks": [{"script": "last.py"}]})]),
                 report(), report("FAIL")],
        "reviewer": [inspect("candidate.txt"), inspect("reference.txt"), report()],
        "check": [signed("candidate.txt"), signed("reference.txt")],
    }))
    workflow = WorkflowDef.from_dict(raw, tmp_path, known_tools=set(tools))
    runtime = Runtime(workflow, provider, tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        root = runtime.start("Verify the signed release immediately before delivery.")
        assert runtime.workers["n002-reviewer"].report.verdict == "PASS"
        for wid, path in [("n003-check", "candidate.txt"), ("n004-check", "reference.txt")]:
            receipt = runtime.workers[wid].report.check_receipt
            if scoped:
                assert set(receipt["candidate_files"]) == {path}
            else:
                assert receipt is None
        rejections = runtime.log.query(type="report_rejected", worker_id=root.id)
        if mutates:
            assert root.report.verdict == "FAIL"
            rejection, = rejections
            assert rejection["reason"] == "required_review" and "n003-check" in rejection["error"]
        else:
            assert root.report.verdict == "PASS" and not rejections
    finally:
        runtime.log.close()


@pytest.mark.parametrize("change", ["unchanged", "candidate", "baseline", "unpublished", "owner-reopened"])
def test_resumed_root_reuses_unchanged_nested_delivery_only(tmp_path, scoped_review, change):
    workspace, raw, tools = scoped_review
    (workspace.root / "release.txt").write_text("ready", encoding="utf-8")
    (workspace.root / "release.py").write_text(
        "from pathlib import Path\nassert Path('release.txt').read_text() == 'ready'\n",
        encoding="utf-8",
    )
    raw["limits"]["max_concurrent"] = 4
    raw["workers"]["root"].update(can_spawn=["scope_owner", "reviewer"], require_delegated_pass=True)
    local = deepcopy(raw["workers"]["reviewer"])
    raw["workers"]["scope_owner"] = {
        **local, "role": "Sign the local feature and its independent review.", "can_spawn": ["local_review"],
        "required_review": "local_review", "tools": ["run_checks", "spawn", "send_worker", "wait_workers", "report"],
    }
    raw["workers"]["local_review"] = local
    raw["workers"]["reviewer"]["check_scope"] = {
        "checks": [{"script": "release.py"}], "candidate_files": ["release.txt"],
    }
    definition = WorkflowDef.from_dict(raw, tmp_path, known_tools=set(tools))
    owner_id, local_id, final_id = "n002-scope_owner", "n003-local_review", "n004-reviewer"
    check = tool_chunks([("run_checks", {})])
    signed = tool_chunks([("report", {"verdict": "PASS", "summary": "Checked the assigned files.",
                                       "include_check_receipt": True})])
    unpublished = tool_chunks([("report", {"verdict": "PASS", "summary": "Checked the assigned files.",
                                            "include_check_receipt": False})])
    original = Runtime(definition, FakeProvider(TemplateResponder({
        "root": [spawn("scope_owner"), spawn("reviewer"), report()],
        "scope_owner": [spawn("local_review"), check, unpublished if change == "unpublished" else signed],
        "local_review": [check, signed],
        "reviewer": [check, signed],
    })), tmp_path / "run", workspace=workspace, external_tools=tools)
    try:
        root = original.start("Accept the first complete delivery.")
        assert root.report.verdict == "PASS"
        saved = {name: original.workers[name].report.check_receipt for name in (owner_id, local_id)}
        assert saved[local_id] and bool(saved[owner_id]) == (change != "unpublished")
    finally:
        original.log.close()

    if change in {"candidate", "baseline"}:
        target = "candidate.txt" if change == "candidate" else "reference.txt"
        (workspace.root / target).write_text("v2", encoding="utf-8")
    owner_reopened = change == "owner-reopened"
    reopened = Runtime(definition, FakeProvider(TemplateResponder({
        "root": [report(), *([follow(owner_id)] if owner_reopened else []), follow(final_id), report(), report("FAIL")],
        "scope_owner": [check, signed, follow(local_id), signed],
        "local_review": [check, signed],
        "reviewer": [check, signed],
    })), original.dir, workspace=workspace, external_tools=tools, restore=True)
    try:
        root = reopened.auto_resume("Verify the release again.")
        rejections = reopened.log.query(type="report_rejected", worker_id=root.id)
        assert rejections[0]["reason"] == "required_review" and "早于本轮" in rejections[0]["error"]
        assert reopened.workers[final_id].delivery == 2
        if change in {"candidate", "baseline", "unpublished"}:
            assert root.report.verdict == "FAIL"
            assert [event["reason"] for event in rejections] == ["required_review", "delegated_pass"]
            assert owner_id in rejections[-1]["error"]
            if change == "unpublished":
                assert "下游复核已失效" in rejections[-1]["error"] and "早于本轮" in rejections[-1]["error"]
            else:
                assert "验收回执已失效" in rejections[-1]["error"]
            assert reopened.workers[owner_id].delivery == reopened.workers[local_id].delivery == 1
        elif owner_reopened:
            assert root.report.verdict == "PASS" and len(rejections) == 1
            stale_local, = reopened.log.query(type="report_rejected", worker_id=owner_id)
            assert stale_local["reason"] == "required_review" and "早于本轮" in stale_local["error"]
            assert reopened.workers[owner_id].delivery == reopened.workers[local_id].delivery == 2
        else:
            assert root.report.verdict == "PASS" and len(rejections) == 1
            for name, receipt in saved.items():
                assert reopened.workers[name].delivery == 1
                assert reopened.workers[name].report.check_receipt == receipt
                assert len(reopened.log.query(type="checks_result", worker_id=name)) == 1
    finally:
        reopened.log.close()
