import json
import re
from types import SimpleNamespace

import pytest

from forchat.frontend_candidate import (
    check_recovery_workspaces,
    project_path,
    read_saved_receipt,
    require_verified_candidate,
    reusable_failure,
    supplemental_plan,
    validate_plan,
)
from forchat.tools.verify_frontend_candidate import candidate_runner, verify_frontend_candidate


@pytest.mark.parametrize("entry", [
    {"ipc_probe":{"script":"../probe.cjs","sha256":"a"*64,"names":["invoke"]}},
    {"ipc_probe":{"script":"checks/ipc.cjs","sha256":"not-frozen","names":["invoke"]}},
    {"vitest":{"config":"web.ts","names":[]}},
])
def test_invalid_extended_gate_is_rejected(entry):
    plan={"configs":["tsconfig.json"],"vite_config":"vite.config.ts",
          "cases":[{"id":"opens","ready":"main","expected":"ready","steps":[{"type":"evaluate","assert":True}]}]}
    with pytest.raises(ValueError):
        validate_plan({**plan,**entry})


def test_candidate_suite_requires_observable_distinct_assertions():
    case = {"id":"one","ready":"main","expected":"ready",
            "steps":[{"type":"evaluate","js":"()=>true","assert":True}]}
    plan = {"configs":["tsconfig.json"],"vite_config":"vite.config.ts","cases":[case]}
    validate_plan(plan)
    for cases in ([], [case,case], [{**case,"steps":[]}], [{**case,"id":"web-build"}]):
        with pytest.raises(ValueError):
            validate_plan({**plan,"cases":cases})


def test_candidate_plan_keeps_viewport_route_and_query_separate():
    case = {"id":"settings", "ready":"main", "expected":"dark theme persists",
            "query":"mock=1", "route":"#/settings", "viewport":[900,640],
            "steps":[{"type":"reload"},
                     {"type":"evaluate","js":"() => document.documentElement.dataset.theme === 'dark'","assert":True}]}
    plan = {"configs":["tsconfig.web.json"],"vite_config":"vite.config.web.ts","cases":[case]}
    validate_plan(plan)
    for invalid in ({"route":"https://example.com"}, {"query":"mock=1#/chat"},
                    {"viewport":{"width":900,"height":640}}):
        with pytest.raises(ValueError, match="settings"):
            validate_plan({**plan,"cases":[{**case,**invalid}]})


def test_page_owner_cannot_issue_an_integrated_receipt(tmp_path):
    from forchat.frontend_candidate import verify

    case = {"id":"local", "ready":"main", "expected":"page is visible",
            "owners":["owner:page-chat"],
            "steps":[{"type":"evaluate","js":"() => Boolean(document.querySelector('main'))","assert":True}]}
    plan = {"configs":["tsconfig.web.json"],"vite_config":"vite.config.web.ts","cases":[case]}
    with pytest.raises(ValueError, match="唯一页面职责"):
        verify(tmp_path, tmp_path, plan, coverage="declared_suite", page_owner="owner:page-chat")
    with pytest.raises(ValueError, match="唯一页面职责"):
        verify(tmp_path, tmp_path, plan, coverage="page_scope", page_owner="owner:page-other")


@pytest.mark.parametrize("changes", [
    {"route": "#/another-page"},
    {"steps": [{"type": "evaluate", "js": "() => true"}]},
    {"steps": [{"type": "observe_selectors", "selectors": ["body"]}]},
    {"steps": [{"type": "wait", "ms": 7000}]},
    {"steps": [{"type": "click", "selector": "button", "wait_ms": 8000}]},
    {"steps": [{"type": "hover", "selector": "button"}] * 13},
    {"selectors": ["body"] * 9},
])
def test_supplemental_probe_rejects_route_overrides_and_unbounded_steps(changes):
    case = {"id": "open", "route": "#/open", "ready": "main"}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [case]}
    with pytest.raises(ValueError):
        supplemental_plan({"coverage": "declared_suite", "plan": plan}, {"base_case_id": "open", **changes})


def test_model_tool_describes_bounded_probe_fields_and_action_requirements():
    from forchat.tool_bridge import build

    spec = build()["verify_frontend_candidate"][0]["function"]["parameters"]["properties"]["probe"]
    assert spec["required"] == ["base_case_id"]
    assert spec["additionalProperties"] is False
    assert set(spec["properties"]) == {"base_case_id", "viewport", "steps", "selectors", "bounds",
                                      "computed_styles", "pointer_down", "pointer_release", "reduced_motion"}
    assert spec["properties"]["pointer_release"]["type"] == "boolean"
    assert spec["properties"]["reduced_motion"]["enum"] == ["reduce", "no-preference"]
    assert spec["properties"]["viewport"]["minItems"] == spec["properties"]["viewport"]["maxItems"] == 2
    assert spec["properties"]["bounds"]["type"] == "boolean"
    assert {"outline-color", "font-size", "font-weight", "line-height", "width", "height"} <= set(
        spec["properties"]["computed_styles"]["items"]["enum"])
    steps = spec["properties"]["steps"]
    assert steps["maxItems"] == 12
    choices = {action["properties"]["type"]["enum"][0]: action for action in steps["items"]["oneOf"]}
    assert choices["click"]["required"] == ["type", "selector"]
    assert choices["fill"]["required"] == ["type", "selector", "value"]
    assert choices["wait"]["properties"]["ms"]["maximum"] == 2000
    assert all(choice["additionalProperties"] is False for choice in choices.values())


def test_probe_accepts_literal_space_as_a_playwright_key():
    case = {"id": "favorites", "route": "#/favorites", "ready": "main"}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [case]}
    binding = {"coverage": "declared_suite", "plan": plan}
    probe = {"base_case_id": "favorites", "steps": [{"type": "press", "selector": "button", "key": " "}]}
    compiled = supplemental_plan(binding, probe)
    assert compiled["cases"][0]["steps"][0]["key"] == "Space"
    assert probe["steps"][0]["key"] == " "
    with pytest.raises(ValueError, match=r"probe.steps\[0\].key"):
        supplemental_plan(binding, {**probe, "steps": [{"type": "press", "key": "  "}]})


def test_probe_accepts_nine_tab_actions_and_measures_typography():
    case = {"id": "history", "route": "#/history", "ready": "main"}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [case]}
    binding = {"coverage": "page_scope", "plan": plan}
    steps = [{"type": "press", "key": "Tab"}] * 9
    styles = ["font-size", "font-weight", "line-height"]
    compiled, = supplemental_plan(binding, {"base_case_id": "history", "steps": steps,
                                          "selectors": [":focus"], "computed_styles": styles})["cases"]
    assert [action["key"] for action in compiled["steps"][:9]] == ["Tab"] * 9
    assert compiled["steps"][9]["computed_styles"] == styles


def test_browser_receipt_argument_uses_the_returned_file_not_a_digest(tmp_path):
    from forchat.tool_bridge import build

    fields = build()["verify_frontend_candidate"][0]["function"]["parameters"]["properties"]
    pattern = fields["receipt"]["pattern"]
    assert re.fullmatch(pattern, "")
    assert re.fullmatch(pattern, "artifacts/candidate-0123456789ab-01234567/receipt.json")
    bogus = "b69bdfd7d1d986f4c0bdacf441506ada4fdaaf71eb88134ba49b1f6d23c20d85"
    assert not re.fullmatch(pattern, bogus)
    with pytest.raises(ValueError, match="file 字段"):
        read_saved_receipt(tmp_path, bogus)


@pytest.mark.parametrize(("arguments", "fields"), [
    ({"steps": [{"label": 'button.hc-list-item:has-text("连接")', "type": "click"}]},
     ("probe.steps[0].label", "probe.steps[0].selector")),
    ({"viewports": None}, ("probe.viewports", "viewport")),
    ({"viewport": [900, "640"]}, ("probe.viewport[1]",)),
    ({"bounds": "true"}, ("probe.bounds", "布尔值")),
    ({"computed_styles": ["background-image"], "selectors": ["body"]}, ("probe.computed_styles[0]",)),
    ({"pointer_down": "button"}, ("probe.pointer_down", "probe.selectors")),
])
def test_probe_errors_identify_the_field_to_fix(arguments, fields):
    with pytest.raises(ValueError) as error:
        supplemental_plan({}, {"base_case_id": "settings-backup-empty-lifecycle", **arguments})
    assert all(field in str(error.value) for field in fields)


def test_probe_does_not_rerun_when_asked_for_two_modes():
    def unexpected_execution(**kwargs):
        raise AssertionError("conflicting probe ran")

    token = candidate_runner.set(unexpected_execution)
    try:
        result = verify_frontend_candidate(probe={"base_case_id": "favorites-filter-detail"}, native_ipc=True)
        assert result.startswith("错误：")
        assert "probe" in result and "native_ipc" in result
    finally:
        candidate_runner.reset(token)


def test_probe_normalizes_misplaced_rerun_reason_before_validation():
    plan = {"coverage": "declared_suite", "plan": {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts",
            "cases": [{"id": "history", "route": "#/history", "ready": "main"}]}}
    calls = []

    def runner(*, probe, rerun_reason=""):
        supplemental_plan(plan, probe)
        calls.append(rerun_reason)
        return {"commit": "a" * 40, "file": "artifacts/probe-aaaaaaaaaaaa-12345678/receipt.json",
                "coverage": "supplemental", "passed": True, "checks": []}

    token = candidate_runner.set(runner)
    try:
        probe = {"base_case_id": "history", "rerun_reason": " 核对历史筛选 "}
        assert json.loads(verify_frontend_candidate(probe=probe))["passed"]
        assert json.loads(verify_frontend_candidate(probe=probe, rerun_reason=probe["rerun_reason"]))["passed"]
        for invalid in (None, "x" * 501):
            assert "不超过 500 字" in verify_frontend_candidate(probe={**probe, "rerun_reason": invalid})
        assert "不一致" in verify_frontend_candidate(probe=probe, rerun_reason="另一个原因")
        assert probe["rerun_reason"] == " 核对历史筛选 "
        assert calls == ["核对历史筛选", "核对历史筛选"]
    finally:
        candidate_runner.reset(token)


@pytest.fixture
def frozen_browser(monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    from forchat import frontend_candidate_browser

    launch = frontend_candidate_browser._launch

    def launch_or_skip(driver):
        try:
            return launch(driver)
        except playwright.Error as error:
            pytest.skip(f"Chromium unavailable: {error}")

    monkeypatch.setattr(frontend_candidate_browser, "_launch", launch_or_skip)
    return frontend_candidate_browser


@pytest.mark.parametrize("include_bounds", [False, True])
def test_probe_observes_the_same_playwright_locator_it_clicks(tmp_path, frozen_browser, include_bounds):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        '<meta charset="utf-8"><main style="position:absolute;left:5px;top:7px;width:100px;height:80px">'
        '<button onclick="this.hidden=true">应用</button></main>', encoding="utf8",
    )
    selector = 'button:has-text("应用")'
    hidden = 'button[hidden]:has-text("应用")'
    missing = 'button:has-text("取消")'
    base = {"id": "settings", "route": "#/settings", "ready": "main"}
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts", "cases": [base]}
    probe = {"base_case_id": "settings", "steps": [{"type": "click", "selector": selector, "wait_ms": 0}],
             "selectors": [selector, hidden, missing, "main"]}
    if include_bounds:
        probe["bounds"] = True
    rows = []
    supplement = supplemental_plan({"coverage": "declared_suite", "plan": plan}, probe)
    frozen_browser.verify_pages(dist, supplement["cases"], tmp_path, rows, keep_route=True)
    row, = rows
    assert row["passed"], row.get("actual")
    observed, = [step["value"] for step in row["steps"] if step["type"] == "observe_selectors"]
    if include_bounds:
        assert observed == {
            selector: {"count": 1, "box": None},
            hidden: {"count": 1, "box": None},
            missing: {"count": 0, "box": None},
            "main": {"count": 1, "box": {"x": 5, "y": 7, "width": 100, "height": 80}},
        }
    else:
        assert observed == {selector: 1, hidden: 1, missing: 0, "main": 1}
    assert (tmp_path / row["screenshot"]).is_file()


def test_probe_reads_focus_and_captures_trusted_pointer_down_without_clicking(tmp_path, frozen_browser):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("""
        <main>
          <button id="target" onclick="location.hash='#/clicked'">Action</button>
          <button id="navigates" onpointerdown="location.hash='#/moved'">Navigate</button>
        </main>
        <style>
          #target:focus-visible { outline: 2px solid #07c160; outline-offset: 2px }
          #target:active { background-color: #dfdfdf; filter: brightness(0.94) }
        </style>
    """, encoding="utf8")
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts",
            "cases": [{"id": name, "route": "#/calls", "ready": "main"} for name in ("focus", "press", "escape")]}
    binding = {"coverage": "declared_suite", "plan": plan}
    probes = [
        {"base_case_id": "focus", "steps": [{"type": "press", "key": "Tab"}],
         "selectors": ["#target:focus-visible"], "computed_styles": ["outline-width", "outline-color", "outline-offset"]},
        {"base_case_id": "press", "pointer_down": "#target",
         "selectors": ["#target:active"], "computed_styles": ["background-color", "filter"]},
        {"base_case_id": "escape", "pointer_down": "#navigates", "selectors": ["#navigates:active"]},
    ]
    cases = [supplemental_plan(binding, p)["cases"][0] for p in probes]
    rows = []
    frozen_browser.verify_pages(dist, cases, tmp_path, rows, keep_route=True)
    focus, pressed, escaped = rows
    assert focus["passed"], focus.get("actual")
    sampled = next(s["value"] for s in focus["steps"] if s["type"] == "observe_selectors")
    assert sampled == {"#target:focus-visible": {"count": 1, "computed_styles": {
        "outline-width": "2px", "outline-color": "rgb(7, 193, 96)", "outline-offset": "2px",
    }}}
    assert pressed["passed"], pressed.get("actual")
    down = pressed["steps"][-1]
    assert down["value"] == {"#target:active": {"count": 1, "computed_styles": {
        "background-color": "rgb(223, 223, 223)", "filter": "brightness(0.94)",
    }}}
    assert down["pointer_down"]["trusted_down"]
    assert not down["pointer_down"]["click_seen"] and not down["pointer_down"]["pointer_up_seen"]
    assert pressed["screenshot_state"] == "pointer_down" and (tmp_path / pressed["screenshot"]).is_file()
    assert pressed["runtime"]["entry"].endswith("#/calls")
    assert not escaped["passed"] and "离开冻结路由" in escaped["actual"] and "screenshot" not in escaped


def test_probe_keeps_computed_dimensions_distinct_from_rendered_bounds(tmp_path, frozen_browser):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        '<main id="icon" style="width:12px;height:14px;border:1px solid;transform:scale(2)"></main>',
        encoding="utf8",
    )
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts",
            "cases": [{"id": "icon", "route": "#/chat", "ready": "#icon"}]}
    probe = {"base_case_id": "icon", "selectors": ["#icon"], "bounds": True,
             "computed_styles": ["width", "height"]}
    supplemental = supplemental_plan({"coverage": "declared_suite", "plan": plan}, probe)
    rows = []
    frozen_browser.verify_pages(dist, supplemental["cases"], tmp_path, rows, keep_route=True)
    row, = rows
    assert row["passed"], row.get("actual")
    observed = next(step["value"]["#icon"] for step in row["steps"] if step["type"] == "observe_selectors")
    assert observed["computed_styles"] == {"width": "12px", "height": "14px"}
    assert (observed["box"]["width"], observed["box"]["height"]) == (28, 32)


def test_declared_script_checks_require_safe_frozen_paths_and_unique_ids():
    case = {"id":"page", "ready":"main", "expected":"main page",
            "steps":[{"type":"evaluate","js":"() => Boolean(document.querySelector('main'))","assert":True}]}
    design = {"id":"design","script":"checks/design.py","sha256":"a" * 64}
    suite = {"config":"vitest.config.ts", "files":["src/renderer/page.test.ts"],"names":["main page renders"]}
    manifest = {"configs":["tsconfig.web.json"],"vite_config":"vite.config.web.ts","cases":[case],
                "python_checks":[design],"vitest":suite}
    validate_plan(manifest)
    for invalid in ({"id":"web-build"},{"id":"page"},{"script":"../design.py"},{"sha256":"changed"}):
        with pytest.raises(ValueError):
            validate_plan({**manifest,"python_checks":[{**design,**invalid}]})
    for target in ("../secret.test.ts", "--config=test.vitest.ts", "src/**/*.test.ts"):
        with pytest.raises(ValueError, match="vitest.files"):
            validate_plan({**manifest,"vitest":{**suite,"files":[target]}})
    validate_plan({**manifest, "vitest": {**suite, "file_hashes": {suite["files"][0]: "f" * 64}}})
    for hashes in ([], {}, {"other.test.ts": "f" * 64}, {suite["files"][0]: "not-a-hash"}):
        with pytest.raises(ValueError, match="vitest.file_hashes"):
            validate_plan({**manifest, "vitest": {**suite, "file_hashes": hashes}})


def test_candidate_asset_cannot_escape_build_directory(tmp_path):
    with pytest.raises(ValueError):
        project_path(tmp_path,"../private.json")


def test_screenshot_open_uses_frozen_receipt_digest(tmp_path):
    from hashlib import sha256

    from forchat.frontend_candidate import open_receipt_screenshot

    run = tmp_path / "run"
    workspace = tmp_path / "workspace"
    folder = run / "artifacts/candidate-0123456789ab-01234567"
    folder.mkdir(parents=True)
    workspace.mkdir()
    image = b"\x89PNG\r\n\x1a\n" + b"browser evidence"
    filename = folder / "01.png"
    filename.write_bytes(image)
    receipt = {
        "file": (folder / "receipt.json").relative_to(run).as_posix(),
        "checks": [{"id": "open", "screenshot": filename.name, "image_sha256": sha256(image).hexdigest()}],
    }
    marker = open_receipt_screenshot(run, receipt, "open", workspace)
    assert marker.endswith(".png@@")
    assert list(workspace.rglob("*.png"))[0].read_bytes() == image
    filename.write_bytes(image + b"changed")
    with pytest.raises(ValueError, match="与原始回执不一致"):
        open_receipt_screenshot(run, receipt, "open", workspace)


def test_read_failure_details_keeps_the_original_receipt_and_never_executes(tmp_path):
    filename = "artifacts/candidate-123456789abc-12345678/receipt.json"
    path = tmp_path / filename
    path.parent.mkdir(parents=True)
    failed = {"id":"back","passed":False,"expected":"list visible","actual":"False",
              "steps":[{"type":"click","label":"back"}],"viewport":[960,640],"screenshot":"11.png"}
    stored = {"file":filename,"passed":False,"commit":"a"*40,"archive_sha256":"b"*64,
              "plan_sha256":"c"*64,"checks":[failed]}
    path.write_text(json.dumps(stored),encoding="utf8")
    token = candidate_runner.set(lambda name: read_saved_receipt(tmp_path,name))
    try:
        response = json.loads(verify_frontend_candidate(receipt=filename))
        assert response["source"]=="saved_receipt" and response["checks"]==[failed]
        with pytest.raises(ValueError):
            verify_frontend_candidate(receipt="../"+filename)
    finally:
        candidate_runner.reset(token)


def test_page_scope_summary_gives_the_worker_executable_receipt_arguments():
    filename = "artifacts/candidate-123456789abc-12345678/receipt.json"
    row = {"id": "calls-list", "passed": True, "steps": [{"type": "click", "label": "返回"}]}
    saved = {"file": filename, "passed": True, "commit": "a" * 40, "archive_sha256": "b" * 64,
             "plan_sha256": "c" * 64, "coverage": "page_scope", "page_owner": "owner:page-calls",
             "checks": [row]}
    calls = []

    def runner(name=None):
        calls.append(name)
        assert name in (None, filename)
        return saved

    token = candidate_runner.set(runner)
    try:
        summary = json.loads(verify_frontend_candidate())
        assert summary["readback"] == {"receipt": summary["file"]}
        assert "传 file" not in summary["acceptance_note"]
        detail = json.loads(verify_frontend_candidate(case_id=row["id"], **summary["readback"]))
        assert detail["commit"] == saved["commit"] and detail["case"] == row
        assert calls == [None, filename]
    finally:
        candidate_runner.reset(token)


def test_read_one_passing_case_returns_actual_steps_without_rerunning(tmp_path):
    filename = "artifacts/candidate-123456789abc-12345678/receipt.json"
    path = tmp_path / filename
    path.parent.mkdir(parents=True)
    steps = [{"type": "evaluate", "label": "received in target chat", "value": True}]
    case = {"id": "forward", "passed": True, "steps": steps, "screenshot": "01.png"}
    saved = {"file": filename, "commit": "a" * 40, "checks": [{"id": "local"}, case]}
    path.write_text(json.dumps(saved), encoding="utf8")
    reads = []

    def read_existing(name):
        reads.append(name)
        return read_saved_receipt(tmp_path, name)

    token = candidate_runner.set(read_existing)
    try:
        result = json.loads(verify_frontend_candidate(receipt=filename, case_id="forward"))
        assert result == {"commit": saved["commit"], "file": filename, "case": case}
        assert "错误" in verify_frontend_candidate(receipt=filename, case_id="forward", rerun_reason="new evidence")
        assert reads == [filename]
    finally:
        candidate_runner.reset(token)


def test_reuse_requires_exact_candidate_plan_build_and_intact_assertion_evidence(tmp_path):
    import hashlib
    name = "artifacts/candidate-123456789abc-01234567/receipt.json"
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    shot = path.parent / "01.png"
    shot.write_bytes(b"frame")
    row = {"id":"back","passed":False,"failure_kind":"assertion","screenshot":"01.png",
           "image_sha256":hashlib.sha256(shot.read_bytes()).hexdigest()}
    receipt = {"file":name,"commit":"c","plan_sha256":"p","verifier_build":"b","passed":False,"checks":[row]}
    path.write_text(json.dumps(receipt))
    args = (tmp_path,"c","p","b",{"back"})
    assert reusable_failure(*args)["source"]=="unchanged_candidate_receipt"
    for args_changed in ((tmp_path,"new","p","b",{"back"}), (tmp_path,"c","new","b",{"back"}),
                         (tmp_path,"c","p","new",{"back"}), (tmp_path,"c","p","b",{"extra","back"})):
        assert reusable_failure(*args_changed) is None
    row.pop("failure_kind")
    path.write_text(json.dumps(receipt))
    assert reusable_failure(*args) is None
    row["failure_kind"]="assertion"
    path.write_text(json.dumps(receipt))
    shot.write_bytes(b"changed")
    assert reusable_failure(*args) is None


def test_scoped_recovery_rejects_a_workspace_from_a_previous_run(tmp_path):
    root = tmp_path / "current"
    worker = SimpleNamespace(id="n003", workspace_path=str(tmp_path / "archived"))
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=root),workers={"n003":worker})
    with pytest.raises(ValueError,match="n003"):
        check_recovery_workspaces(runtime)
    worker.workspace_path=str(root / ".worktrees" / "slice")
    check_recovery_workspaces(runtime)


def test_final_gate_rejects_pass_from_an_earlier_commit(tmp_path,monkeypatch):
    runtime = SimpleNamespace(dir=tmp_path,workspace=SimpleNamespace(root=tmp_path),workers={})
    folder = tmp_path/"artifacts/candidate-test"
    folder.mkdir(parents=True)
    sha = "f"*40
    monkeypatch.setattr("forchat.frontend_candidate.git_at",lambda *a,**k:SimpleNamespace(returncode=0,stdout=sha))
    receipt = {"passed":True,"commit":"a"*40,"archive_sha256":"c"*64}
    (folder/"receipt.json").write_text(json.dumps(receipt))
    with pytest.raises(ValueError):
        require_verified_candidate(runtime)
    (folder/"receipt.json").write_text(json.dumps({**receipt,"commit":sha,"coverage":"entry_smoke"}))
    with pytest.raises(ValueError):
        require_verified_candidate(runtime)
    page_folder = tmp_path / "artifacts/candidate-page"
    page_folder.mkdir()
    (page_folder / "receipt.json").write_text(json.dumps({**receipt, "commit":sha, "coverage":"page_scope"}))
    with pytest.raises(ValueError):
        require_verified_candidate(runtime)
    probe_folder = tmp_path / f"artifacts/probe-{sha[:12]}-12345678"
    probe_folder.mkdir()
    (probe_folder / "receipt.json").write_text(json.dumps({**receipt, "commit":sha, "coverage":"supplemental"}))
    with pytest.raises(ValueError):
        require_verified_candidate(runtime)
    (folder/"receipt.json").write_text(json.dumps({**receipt,"commit":sha}))
    assert require_verified_candidate(runtime)==receipt["archive_sha256"]
