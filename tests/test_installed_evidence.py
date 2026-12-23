"""Offline checks of the host-only installation evidence preflight."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat import installed_delivery, installed_runner
from forchat.installed_binding import bind_runtime, pin_registration, pinned_registration, register
from forchat.installed_delivery import installer_digest
from forchat.installed_evidence import in_run_installed_evidence_problem, installed_evidence_problem
from forchat.primitives import EventLog

_COMMIT = "a" * 40
_CASE = "launch"


@pytest.fixture
def existing_record(tmp_path):
    profile = tmp_path / ".sessions"
    target = tmp_path / "target"
    target.mkdir()
    (target / "adapter.py").write_text("pass\n", encoding="utf-8")
    config = target / "config.json"
    config.write_text(json.dumps({"project_id": "example", "workspace": "source", "adapter": "adapter.py",
                                  "exe": "app.exe", "database": "data.db", "write_roots": ["."]}), encoding="utf-8")
    registration = register(profile, config)
    runs = tmp_path / ".runs"
    install_id = "installed-test"
    run = runs / install_id
    artifacts = run / "artifacts"
    artifacts.mkdir(parents=True)
    (run / "workflow.json").write_text('{"name":"installed-delivery"}', encoding="utf-8")
    (run / "installed-project.json").write_text(json.dumps(registration), encoding="utf-8")
    installer = artifacts / "setup.exe"
    header = bytearray(64)
    header[:2] = b"MZ"
    header[60:64] = len(header).to_bytes(4, "little")
    installer.write_bytes(header + b"PE\0\0" + b"test receipt fixture")
    renderer = "resources/app/out/renderer/index.html"
    payload = {"app.exe": "b" * 64, renderer: "c" * 64}
    manifest = {"candidate": "candidate-1", "source_commit": _COMMIT, "installer": str(installer),
                "installer_sha256": installer_digest(installer), "payload": payload, "renderer_entry": renderer}
    installed = tmp_path / "isolated" / "installed"
    executable = installed / "app.exe"
    renderer_url = (installed / renderer).as_uri() + "#/settings"
    processes = [{"pid": pid, "executable": str(executable), "renderer_url": renderer_url} for pid in (100, 101)]
    receipt_id = "d" * 32
    event = {"receipt": receipt_id, "path": f"artifacts/acceptance-{receipt_id}.json", "case": _CASE,
             "formal": True, "ok": True, "candidate": manifest["candidate"],
             "installer_sha256": manifest["installer_sha256"], "renderer_entry": renderer,
             "renderer_entry_sha256": payload[renderer], "startup_processes": processes}
    record = {**event, "kind": "passed", "visits": [100, 101], "installed": str(executable),
              "assertions": [{"status": "passed"}]}
    (run / event["path"]).write_text(json.dumps(record), encoding="utf-8")
    log = EventLog(run)
    try:
        log.append("worker_created", worker_id="coordinator", parent=None)
        log.append("installer_frozen", manifest=manifest)
        log.append("installed_case", **event)
        log.append("report", worker_id="coordinator", report={"verdict": "PASS"})
        log.append("run_finished", status="done")
    finally:
        log.close()
    requirement = {"profile": str(profile), "project_id": "example", "installed_run_id": install_id}
    return runs, run, requirement


def test_exact_existing_proof_still_needs_attested_isolated_executor(existing_record):
    runs, run, requirement = existing_record
    assert "隔离 Windows 目标" in installed_evidence_problem(runs, requirement, _COMMIT)
    assert "一致的源码提交" in installed_evidence_problem(runs, requirement, "0" * 40)
    (run / "installed-project.json").write_text('{"project_id":"different"}', encoding="utf-8")
    assert "未绑定本项目" in installed_evidence_problem(runs, requirement, _COMMIT)


def test_zip_and_inexact_startup_receipt_cannot_pass_existing_evidence(existing_record):
    runs, run, requirement = existing_record
    receipt = next((run / "artifacts").glob("acceptance-*.json"))
    record = json.loads(receipt.read_text(encoding="utf-8"))
    record["visits"] = []
    receipt.write_text(json.dumps(record), encoding="utf-8")
    assert "真实首启" in installed_evidence_problem(runs, requirement, _COMMIT)

    (run / "artifacts/setup.exe").write_bytes(b"PK" + b"portable archive")
    assert "便携 ZIP" in installed_evidence_problem(runs, requirement, _COMMIT)


@pytest.mark.parametrize("change", ["old-launcher-pid-only", "duplicate-pid", "different-renderer", "another-image"])
def test_unverified_or_tampered_startup_identity_is_not_replayed_as_pass(existing_record, change):
    runs, run, requirement = existing_record
    receipt = next((run / "artifacts").glob("acceptance-*.json"))
    record = json.loads(receipt.read_text(encoding="utf-8"))
    if change == "old-launcher-pid-only":
        record.pop("startup_processes")
    elif change == "duplicate-pid":
        record["visits"] = [100, 100]
    elif change == "different-renderer":
        record["startup_processes"][0]["renderer_url"] = "http://127.0.0.1/"
    else:
        record["startup_processes"][0]["executable"] = record["installed"].replace("app.exe", "other.exe")
    receipt.write_text(json.dumps(record), encoding="utf-8")
    assert "真实首启" in installed_evidence_problem(runs, requirement, _COMMIT)


def test_preflight_cli_only_reads_a_registered_project_and_never_starts_a_runner(existing_record, monkeypatch, capsys):
    runs, _, requirement = existing_record
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(runs.parent))

    def not_readonly(*args, **kwargs):
        pytest.fail("a read-only request tried to initialize execution")

    for name in ("make_provider", "bind_runtime", "register"):
        monkeypatch.setattr(installed_runner, name, not_readonly)
    args = ["example", "--check-evidence", requirement["installed_run_id"], "--source-commit", _COMMIT]
    assert installed_runner.main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "pending" and "隔离 Windows 目标" in result["reason"]
    with pytest.raises(SystemExit) as rejected:
        installed_runner.main([*args, "--register"])
    assert rejected.value.code == 2
    assert "项目编号无效" in installed_evidence_problem(
        runs, {**requirement, "project_id": "../other"}, _COMMIT)
    assert "运行编号无效" in installed_evidence_problem(
        runs, {**requirement, "installed_run_id": "../other"}, _COMMIT)


def test_preflight_cli_honors_the_explicit_project_and_run_directories(existing_record, monkeypatch, capsys):
    runs, _, requirement = existing_record
    monkeypatch.setattr(installed_runner, "__file__", str(runs.parent / "other/forchat/installed_runner.py"))
    args = ["example", "--check-evidence", requirement["installed_run_id"], "--source-commit", _COMMIT,
            "--profile", requirement["profile"], "--runs-root", str(runs)]
    assert installed_runner.main(args) == 1
    assert "隔离 Windows 目标" in json.loads(capsys.readouterr().out)["reason"]


@pytest.fixture
def isolated_case(existing_record, monkeypatch):
    runs, old_run, requirement = existing_record
    requirement = {**requirement, "installed_run_id": "installed-isolated"}
    profile = Path(requirement["profile"])
    config = runs.parent / "target/config.json"
    adapter = config.with_name("adapter.py")
    adapter.write_text(
        """from pathlib import PureWindowsPath

def freeze():
    raise AssertionError('the exact candidate is already frozen')

def typecheck():
    raise AssertionError('the route does not need a second build')

def exercise_isolated_windows(request, capture):
    plan = request['plan']
    manifest = request['manifest']
    identity = request['identity']
    if plan.get('test_mutation') == 'stale':
        identity = dict(identity, request_id='0' * 32)
    dest = PureWindowsPath('C:/Tests/instance/installed')
    exe = str(dest / request['exe'])
    renderer = (dest / manifest['renderer_entry']).as_uri() + '#/settings'
    pids = [301, 302] if plan.get('test_mutation') != 'same-pid' else [301, 301]
    shot = capture('example.png', bytes.fromhex('89504e470d0a1a0a'))
    rows = [
        {'step': index, 'visit': visit, 'expected': step, 'status': 'passed', 'screenshot': shot}
        for visit in (1, 2) for index, step in enumerate(plan['steps'], 1)
    ]
    if plan.get('test_mutation') == 'missing-step':
        rows.pop()
    measurement = {
        'ok': True, 'installed': exe, 'profile': str(dest.parent / 'profile'),
        'database': str(dest.parent / 'profile/data.db'), 'visits': pids,
        'assertions': rows,
        'startup_processes': [{'pid': pid, 'executable': exe, 'renderer_url': renderer} for pid in pids],
    }
    return {'proof': {
        'request': identity, 'guest_id': 'test-disposable-guest',
        'platform': 'win32', 'destroyed': plan.get('test_mutation') != 'not-destroyed',
    }, 'measurement': measurement}
""", encoding="utf-8")
    configuration = json.loads(config.read_text(encoding="utf8"))
    config.write_text(json.dumps({**configuration, "isolated_windows_executor": "windows-test-lab"}), encoding="utf8")
    registration = register(profile, config)
    run = runs / requirement["installed_run_id"]
    run.mkdir()
    (run / "workflow.json").write_text('{"name":"installed-delivery"}', encoding="utf8")
    pin_registration(run, registration)
    log = EventLog(run)
    manifest = next(e["manifest"] for e in EventLog.iter_existing(old_run) if e["type"] == "installer_frozen")
    installer = run / log.artifact("setup.exe", (old_run / "artifacts/setup.exe").read_bytes())
    manifest = {**manifest, "installer": str(installer)}
    log.append("worker_created", worker_id="coordinator", parent=None)
    log.append("installer_frozen", manifest=manifest)
    workspace = config.parent / "source"
    workspace.mkdir()
    runtime = SimpleNamespace(dir=run, log=log, workspace=SimpleNamespace(root=workspace), external={}, guard=None)
    bind_runtime(runtime, config, registration=registration)

    def local_install_forbidden(*args, **kwargs):
        pytest.fail("a registered isolated executor fell back to the local installer")

    monkeypatch.setattr(installed_delivery, "run", local_install_forbidden)
    try:
        yield runs, run, requirement, manifest, runtime.installed_delivery
    finally:
        log.close()


def _run_isolated_case(service, *, mutation=None, case=_CASE):
    plan = {"case": case, "restart": True, "steps": [
        {"op": "click", "selector": "button"},
        {"op": "visible", "selector": "main"},
    ]}
    if mutation:
        plan["test_mutation"] = mutation
    return service.verify({"candidate": "candidate-1", "plan": plan})


def test_registered_isolated_case_signs_same_package_and_rechecks_receipt_bytes(isolated_case):
    runs, run, requirement, manifest, service = isolated_case
    result = _run_isolated_case(service)
    assert result["ok"], result
    service.rt.log.append("report", worker_id="coordinator", report={"verdict": "PASS"})
    service.rt.log.append("run_finished", status="done")
    service.rt.log.close()

    assert installed_evidence_problem(
        runs, requirement, _COMMIT, installer_sha256=manifest["installer_sha256"]) is None
    assert "本轮签收的安装包" in installed_evidence_problem(
        runs, requirement, _COMMIT, installer_sha256="0" * 64)
    shot = next((run / "artifacts").glob("*.png"))
    image = shot.read_bytes()
    shot.write_bytes(image + b"tamper")
    assert "真实首启" in installed_evidence_problem(runs, requirement, _COMMIT)
    shot.write_bytes(image)
    receipt = run / result["artifact"]
    receipt.write_bytes(receipt.read_bytes() + b"\n")
    assert "回执内容已变化" in installed_evidence_problem(runs, requirement, _COMMIT)


@pytest.mark.parametrize("mutation", ["stale", "not-destroyed", "same-pid", "missing-step"])
def test_isolated_case_rejects_inexact_lifecycle_or_measurement(isolated_case, mutation):
    *_, service = isolated_case
    result = _run_isolated_case(service, mutation=mutation)
    assert result["kind"] == "blocked"
    event, = service.rt.log.query(type="installed_case")
    assert "isolated_windows" not in event


def test_registered_executor_has_to_use_a_fresh_disposable_guest(isolated_case):
    *_, service = isolated_case
    assert _run_isolated_case(service)["ok"]
    assert _run_isolated_case(service, case="different-scenario")["kind"] == "blocked"


@pytest.mark.parametrize("template", ["installed_verify", "final_verify"])
def test_heavy_signs_only_the_designated_reviewers_current_installer_and_delivery(isolated_case, template):
    _, run, _, manifest, service = isolated_case
    reviewer, delivery = f"n009-{template}", 2
    service.rt.log.append("worker_created", worker_id=reviewer, template=template, parent="coordinator")
    assert _run_isolated_case(service)["ok"]
    events = [{**row, "worker_id": reviewer, "delivery": delivery}
              if row["type"] in ("installed_case", "installer_frozen") else row
              for row in service.rt.log.read()]
    report = {"type": "report", "worker_id": reviewer, "delivery": delivery,
              "report": {"verdict": "PASS", "status": "done"}}
    binding = pinned_registration(run)
    installer_sha = manifest["installer_sha256"]

    def problem(rows, *, commit=_COMMIT, digest=installer_sha, authority=binding, require_report=True):
        return in_run_installed_evidence_problem(run, rows, authority, commit, digest, reviewer, delivery,
                                                 reviewer_template=template, require_report=require_report)

    assert not any(row["type"] == "run_finished" for row in events)
    assert problem([*events, report]) is None
    assert problem(events, require_report=False) is None
    assert "一致的源码提交" in problem([*events, report], commit="0" * 40)
    assert "本轮签收的安装包" in problem([*events, report], digest="f" * 64)
    assert "未绑定本项目" in problem([*events, report], authority={**binding, "adapter_sha256": "0" * 64})
    assert "通过报告" in problem([*events, {**report, "delivery": delivery - 1}])
    assert "通过报告" in problem([*events, {**report, "report": {"verdict": "PASS", "status": "killed"}}])
    assert "通过报告" in problem([*events, report, {"type": "installer_frozen", "manifest": manifest,
                                                  "worker_id": reviewer}])

    case = next(row for row in events if row["type"] == "installed_case")
    assert "尚未覆盖最新安装回执" in problem([*events, report, case])
    for difference in ({"worker_id": "n002-workbench"}, {"delivery": delivery - 1}):
        stale = [{**row, **difference} if row is case else row for row in events]
        assert "真实首启" in problem([*stale, report])


def test_verify_installed_describes_nested_plan_without_changing_the_call():
    from forchat.installed_checks import ASSERTIONS
    from forchat.tool_bridge import bind_tool_context
    from forchat.tools.installed import current_delivery

    request = {"candidate": "frozen-candidate", "plan": {
        "case": "updated setting", "restart": True, "fresh_profile": True,
        "steps": [{"op": "click", "selector": "button"}, {"op": "visible", "selector": "main"},
                  {"op": "value", "selector": "input", "value": ""},
                  {"op": "count", "selector": ".error", "value": 0}],
        "database_check": {"after_step": 1, "table": "settings", "where": {"key": "current"},
                           "column": "value", "json_path": ["enabled"], "equals": True},
    }}
    service = SimpleNamespace(verify=lambda payload: payload)
    spec, invoke = bind_tool_context("verify_installed", current_delivery, service)["verify_installed"]
    parameters = spec["function"]["parameters"]
    assert parameters["required"] == ["candidate", "plan"]
    plan_schema = parameters["properties"]["plan"]
    assert plan_schema["required"] == ["case", "steps"]
    assert plan_schema["additionalProperties"] is False
    assert "与 candidate、plan 同层" in parameters["properties"]["revision_reason"]["description"]
    step = plan_schema["properties"]["steps"]["items"]
    assert step["required"] == ["op"] and step["additionalProperties"] is False
    assert set(step["properties"]["op"]["enum"]) == ASSERTIONS | {"inspect", "click", "fill", "press"}
    operands = {clause["then"]["required"][0]: set(clause["if"]["properties"]["op"]["enum"])
                for clause in step["allOf"]}
    assert operands == {"value": {"attr", "count", "css", "fill", "text", "url", "value"},
                        "attr": {"attr", "css"}, "key": {"press"}}
    formal = plan_schema["allOf"][0]["else"]["properties"]["steps"]["allOf"]
    assert [set(item["contains"]["properties"]["op"]["enum"]) for item in formal] == [{"click"}, ASSERTIONS]
    database = plan_schema["properties"]["database_check"]
    assert set(database["required"]) == set(request["plan"]["database_check"])
    assert database["properties"]["where"]["type"] == "object"
    assert database["properties"]["json_path"]["items"]["type"] == "string"
    assert installed_delivery.validate_installed_plan(request["plan"], isolated=True)[2]
    assert json.loads(invoke(json.dumps(request))) == {**request, "revision_reason": ""}


@pytest.mark.parametrize(("step", "missing"), [
    ({"op": "value", "selector": "input"}, "value"),
    ({"op": "css", "selector": "main", "value": "block"}, "attr"),
    ({"op": "press"}, "key"),
])
def test_invalid_step_is_rejected_before_isolated_execution(isolated_case, step, missing):
    from forchat.tool_bridge import bind_tool_context
    from forchat.tools.installed import current_delivery

    *_, service = isolated_case
    evaluator, _ = service.isolated_executor

    def unexpected_execution(*args, **kwargs):
        pytest.fail("a plan with missing step arguments reached the isolated executor")

    service.isolated_executor = evaluator, unexpected_execution
    _, invoke = bind_tool_context("verify_installed", current_delivery, service)["verify_installed"]
    result = invoke(json.dumps({"candidate": "candidate-1", "plan": {
        "case": "probe-settings-observe", "probe": True, "steps": [step],
    }}))
    assert result.startswith("错误：ValueError:") and f"第 1 步 {step['op']}" in result and missing in result
    assert not service.rt.log.query(type="installed_case")


def test_nested_revision_is_audited_without_changing_the_frozen_plan(isolated_case):
    *_, service = isolated_case
    evaluator, exercise = service.isolated_executor
    received = []

    def measure(request, capture):
        received.append(request["plan"])
        reply = exercise(request, capture)
        reply["proof"]["guest_id"] = f"revision-guest-{len(received)}"
        return reply

    service.isolated_executor = evaluator, measure
    plan = {"case": "workbench-install-firstrun-persist", "restart": True, "steps": [
        {"op": "click", "role": "button", "name": "设置"},
        {"op": "text", "selector": "[data-testid=\"settings-panel\"]", "value": "个人信息"},
    ]}
    args = {"candidate": "candidate-1", "plan": plan}
    first = service.verify(args)
    updated = {**plan, "steps": [plan["steps"][0], {**plan["steps"][1], "value": "身份资料"}]}
    reason = "使用当前设置面板实际显示的标题。"
    modified = {**updated, "revision_reason": reason}
    with pytest.raises(ValueError, match="revision_reason"):
        service.verify({**args, "plan": updated})
    for top, nested in (("其他原因", reason), (None, reason), (" ", reason), ("", ""), ("", ["误传数组"])):
        with pytest.raises(ValueError, match="revision_reason"):
            service.verify({**args, "plan": {**updated, "revision_reason": nested}, "revision_reason": top})
    assert len(received) == 1
    revised = service.verify({**args, "plan": modified, "revision_reason": ""})
    record = service.receipt(revised["receipt"])
    assert record["revision_reason"] == reason and record["prior_receipt"] == first["receipt"]
    assert record["plan"] == received[-1] == updated and modified["revision_reason"] == reason
    assert service.rt.log.query(type="installed_case")[-1]["plan_sha256"] == installed_delivery.installed_plan_digest(updated)
    repeated = service.verify({**args, "plan": updated})
    assert service.receipt(repeated["receipt"])["prior_receipt"] == revised["receipt"]


def test_database_after_step_is_not_inferred_from_a_nearby_click(isolated_case):
    *_, service = isolated_case
    plan = {"case": "workbench-install-firstrun-persist", "restart": True, "fresh_profile": True,
            "steps": [{"op": "inspect"}, {"op": "click", "role": "button", "name": "设置"},
                      {"op": "visible", "selector": "[data-testid=\"settings-panel\"]"},
                      {"op": "fill", "selector": "[aria-label=\"自动下载上限\"]", "value": "120"},
                      {"op": "value", "selector": "[aria-label=\"自动下载上限\"]", "value": "120"},
                      {"op": "click", "role": "button", "name": "存储"},
                      {"op": "text", "selector": "[data-testid=\"settings-panel\"]", "value": "存储占用"}],
            "database_check": {"after_step": 7, "table": "settings", "where": {"key": "app"}, "column": "value",
                               "json_path": ["autoDownloadLimitMb"], "equals": 120},
            "revision_reason": "明确复查 SQLite 落盘。"}
    with pytest.raises(ValueError, match="after_step.*实际点击"):
        service.verify({"candidate": "candidate-1", "plan": plan})
    assert not service.rt.log.query(type="installed_case")


def test_legacy_reason_cannot_mask_changed_or_unverified_install_plan():
    from forchat.installed_checks import (
        canonical_installed_plan,
        historical_installed_plan_matches,
        installed_plan_digest,
    )

    current = {"case": "settings", "steps": [{"op": "click", "selector": "button"}]}
    old = {**current, "revision_reason": "同一用例的历史说明"}
    old_digest = installed_plan_digest(old)
    current_digest = installed_plan_digest(current)
    assert canonical_installed_plan(old, " 同一用例的历史说明 ") == (current, "同一用例的历史说明")
    assert historical_installed_plan_matches(old, old_digest, current_digest)
    assert not historical_installed_plan_matches(old, "0" * 64, current_digest)
    changed = {**current, "steps": [{"op": "click", "selector": "a"}]}
    assert not historical_installed_plan_matches(old, old_digest, installed_plan_digest(changed))
