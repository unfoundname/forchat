import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat import installed_checks, installed_delivery
from forchat.installed_delivery import InstalledDelivery, installer_digest
from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope
from forchat.primitives import EventLog


def fresh_plan(value="dark"):
    return {
        "case": "persist first theme",
        "fresh_profile": True,
        "steps": [{"op": "click", "selector": "[aria-label='深色主题']"},
                  {"op": "visible", "selector": "[data-theme='dark']"}],
        "database_check": {
            "after_step": 1, "table": "settings", "where": {"key": "app"},
            "column": "value", "json_path": ["theme"], "equals": value,
        },
    }


def write_database(path, values):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT, value TEXT)")
        db.execute("DELETE FROM settings")
        db.executemany("INSERT INTO settings VALUES (?, ?)", values)
        db.commit()


class InstalledPage:
    url = "file:///isolated/resources/app/out/renderer/index.html"

    def __init__(self, events, fail_click=False):
        self.events = events
        self.fail_click = fail_click

    def locator(self, selector):
        self.events.append(("locate", selector))
        return self

    def inner_text(self):
        return "深色主题"

    def aria_snapshot(self):
        self.events.append("inspect")
        return '- heading "开始使用"'

    def click(self):
        self.events.append("click")
        if self.fail_click:
            raise ValueError("mock locator rejected physical click")

    def to_be_visible(self):
        assert "click" in self.events
        self.events.append("visible")

    def screenshot(self, **_options):
        self.events.append("screenshot")
        return b"mock-ui-transport-pixels"


@pytest.fixture
def transport(monkeypatch):
    events = []
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(expect=lambda target: target))

    def setup(*, before=None, after=None, corrupt=False, failed_click=False, wal=False):
        def launch(exe, profile, env, action, *, renderer_file=None):
            events.append("launch")
            profile.mkdir(exist_ok=True)
            database = profile / "heavy.db"
            if before is not None:
                write_database(database, before)
            page = InstalledPage(events, failed_click)
            action(page, 100 + events.count("launch"))
            if "click" in events and not failed_click and after is not None:
                rows = after(events.count("launch")) if callable(after) else after
                write_database(database, rows)
                events.append("persisted-on-exit")
            if "click" in events and corrupt:
                database.write_bytes(b"this is not SQLite")
            if "click" in events and wal:
                database.with_name("heavy.db-wal").write_bytes(b"uncheckpointed")
            events.append("close")

        monkeypatch.setattr(installed_checks, "with_installed_window", launch)
        return events

    return setup


def installed_service(tmp_path, log):
    header = bytearray(64)
    header[:2], header[60:64] = b"MZ", (64).to_bytes(4, "little")
    fixture = tmp_path / "setup.exe"
    fixture.write_bytes(header + b"PE\0\0")
    manifest = {
        "candidate": "fixture", "installer": str(fixture),
        "installer_sha256": installer_digest(fixture), "payload": {},
    }
    run = SimpleNamespace(dir=log.root, log=log, workspace=SimpleNamespace(root=tmp_path))
    service = InstalledDelivery(run, lambda: manifest, "app.exe", "heavy.db", {})
    service.freeze({})
    return service


def forbid_seed(*_args, **_kwargs):
    pytest.fail("fresh installation accidentally seeded the app database")


def test_fresh_install_action_writes_a_real_readonly_sqlite_receipt(tmp_path, monkeypatch, transport):
    events = transport(after=[("app", '{"theme":"dark"}')])
    monkeypatch.setattr(installed_delivery, "platform", "win32")
    monkeypatch.setattr(installed_checks, "seed_database", forbid_seed)
    monkeypatch.setattr(installed_delivery, "run", lambda *_args, **_kwargs: SimpleNamespace(returncode=0))
    log = EventLog(tmp_path/"run")
    try:
        service = installed_service(tmp_path, log)
        with isolation_scope(ProjectIsolation()), workspace_scope(tmp_path.resolve()):
            outcome = service.verify({"candidate": "fixture", "plan": fresh_plan()})
        receipt = service.receipt(outcome["receipt"])
        assert outcome["ok"] and outcome["kind"] == "passed"
        assert events.count("launch") == 1
        assert events.index("click") < events.index("persisted-on-exit") < events.index("close")
        assert receipt["visits"] == [101] and "seed" not in receipt
        assert [step["status"] for step in receipt["assertions"]] == ["passed", "passed", "passed"]
        db_check = receipt["assertions"][-1]
        assert db_check["actual"]["before"]["file_exists"] is False
        assert db_check["actual"]["after"] == {
            "file_exists": True, "integrity": "ok", "matched": True, "actual": "dark", "type": "str",
            "sha256": hashlib.sha256(Path(receipt["database"]).read_bytes()).hexdigest(),
        }
        assert set(path.name for path in Path(receipt["profile"]).iterdir()) == {"heavy.db"}
        assert service.inspect({"receipt": outcome["receipt"]})["assertions"][-1] == {**db_check, "image_available": False}
    finally:
        log.close()


def test_inspect_mixed_formal_receipt_keeps_database_text_and_verified_ui_images(tmp_path):
    run, workspace = tmp_path / "run", tmp_path / "project"
    workspace.mkdir()
    log = EventLog(run)
    receipt = "a" * 32
    installed = SimpleNamespace(dir=run, log=log, workspace=SimpleNamespace(root=workspace))
    png = b"\x89PNG\r\n\x1a\nmixed receipt fixture"
    shot = log.artifact(hashlib.sha256(png).hexdigest() + ".png", png, preserve_versions=True)
    inspections = []
    service = InstalledDelivery(installed, None, "app.exe", "heavy.db", {}, review_actor=lambda: None,
                                inspect_actor=lambda: inspections.append("authorized"))
    plan = {"case": "workbench-install-firstrun-persist", "restart": True, "fresh_profile": True,
            "database_check": {"after_step": 7, "column": "value", "equals": 120,
                               "json_path": ["autoDownloadLimitMb"], "table": "settings", "where": {"key": "app"}},
            "steps": [{"op": "click", "selector": "button"}, {"op": "visible", "selector": "main"}] * 4}
    after = {"file_exists": True, "integrity": "ok", "sha256": "b" * 64,
             "matched": True, "actual": 120, "type": "int"}
    rows = []
    for visit in (1, 2):
        rows.extend({"step": index, "visit": visit, "expected": step, "status": "passed", "screenshot": shot}
                    for index, step in enumerate(plan["steps"], 1))
        observed = {"after": after}
        if visit == 1:
            observed["before"] = {"file_exists": False, "matched": False}
        rows.append({"step": 9, "visit": visit, "expected": {"op": "database", **plan["database_check"]},
                     "status": "passed", "actual": observed})

    def record():
        data = json.dumps({"receipt": receipt, "formal": True, "ok": True, "plan": plan, "assertions": rows}).encode()
        path = log.artifact(f"acceptance-{receipt}.json", data)
        log.append("installed_case", receipt=receipt, receipt_sha256=hashlib.sha256(data).hexdigest())
        return run / path, data

    try:
        artifact, before = record()
        page = service.inspect({"receipt": receipt, "index": 6})
        assert page["total"] == 18 and page["next"] == 10
        assert [row["image_available"] for row in page["assertions"]] == [True, True, False, True]
        for index, next_index in [(8, 9), (17, None)]:
            selected = service.inspect({"receipt": receipt, "index": index, "image": True})
            assert selected["next"] == next_index
            assert selected["assertions"] == [{**rows[index], "image_available": False}]
        assert artifact.read_bytes() == before
        assert len(inspections) == 3
        for bad in (-1, 18, True):
            with pytest.raises(ValueError, match="index 超出"):
                service.inspect({"receipt": receipt, "index": bad, "image": True})
        image = service.inspect({"receipt": receipt, "index": 0, "image": True})
        assert image.startswith("@@IMAGE:")
        (run / shot).write_bytes(png + b"tampered")
        with pytest.raises(ValueError, match="截图不可读或指纹不一致"):
            service.inspect({"receipt": receipt, "index": 0, "image": True})

        rows[0].pop("screenshot")
        rows[8]["status"] = "failed"
        record()
        for bad in (0, 8):
            with pytest.raises(ValueError, match="该步骤未执行或无截图"):
                service.inspect({"receipt": receipt, "index": bad, "image": True})

        def unauthorized():
            raise ValueError("fixture access denied")

        service.inspect_actor = unauthorized
        with pytest.raises(ValueError, match="fixture access denied"):
            service.inspect({"receipt": receipt, "index": 17, "image": True})
    finally:
        log.close()


def exercise(tmp_path, plan):
    return installed_checks.exercise(tmp_path/"app.exe", tmp_path/"profile", "heavy.db", {}, plan,
                                     lambda name, data: "artifacts/" + name)


@pytest.mark.parametrize("seed_fields", [{}, {"seed": []}])
def test_first_run_probe_observes_lazy_app_without_seeding_or_creating_db(tmp_path, monkeypatch, transport, seed_fields):
    events = transport()
    monkeypatch.setattr(installed_checks, "seed_database", forbid_seed)
    plan = {"case": "probe-first-run", "probe": True, "steps": [{"op": "inspect"}], **seed_fields}
    outcome = exercise(tmp_path, plan)
    assert outcome["ok"] and outcome["visits"] == [101] and "seed" not in outcome
    assert events.count("launch") == 1 and events.count("inspect") == 1
    assert outcome["assertions"][0]["actual"] == '- heading "开始使用"'
    assert not Path(outcome["database"]).exists()


def test_startup_probe_schema_comes_from_a_readonly_snapshot_if_available(tmp_path, monkeypatch, transport):
    transport(before=[("app", '{"theme":"light"}')])
    monkeypatch.setattr(installed_checks, "seed_database", forbid_seed)
    plan = {"case": "probe-first-run", "probe": True, "steps": [{"op": "inspect"}]}
    outcome = exercise(tmp_path, plan)
    assert outcome["ok"] and outcome["seed"] == {
        "inserted": 0, "integrity": "ok", "schema": {"settings": ["key", "value"]},
    }
    path = Path(outcome["database"])
    assert {file.name for file in path.parent.iterdir()} == {"heavy.db"}
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM settings").fetchall() == [("app", '{"theme":"light"}')]


@pytest.mark.parametrize("plan_fields", [
    {}, {"probe": True, "restart": True},
    {"probe": True, "seed": [{"table": "settings", "values": {"key": "app", "value": "{}"}}]},
])
def test_formal_restart_and_explicit_seed_still_require_application_database(tmp_path, transport, plan_fields):
    events = transport()
    plan = {"case": "require SQLite", "steps": fresh_plan()["steps"], **plan_fields}
    with pytest.raises(ValueError, match="应用没有在指定 profile 创建数据库"):
        exercise(tmp_path, plan)
    assert events == ["launch", "close"]


def test_fresh_profile_refuses_existing_database_before_ui_start(tmp_path, transport):
    events = transport()
    profile = tmp_path/"profile"
    profile.mkdir()
    write_database(profile/"heavy.db", [("app", '{"theme":"dark"}')])
    with pytest.raises(ValueError, match="已有文件或数据库"):
        exercise(tmp_path, fresh_plan())
    assert not events


def test_first_start_value_already_matches_and_is_not_credited_to_click(tmp_path, transport):
    events = transport(before=[("app", '{"theme":"dark"}')])
    outcome = exercise(tmp_path, fresh_plan())
    assert not outcome["ok"] and "click" not in events
    assert outcome["assertions"][0]["status"] == "failed"
    receipt = outcome["assertions"][-1]
    assert receipt["status"] == "unreached" and receipt["actual"]["before"]["matched"]


def test_database_receipt_refers_to_each_visit_when_restarted(tmp_path, transport):
    transport(after=lambda visit: [("app", json.dumps({"theme": "dark" if visit == 1 else "light"}))])
    outcome = exercise(tmp_path, {**fresh_plan(), "restart": True})
    rows = [row for row in outcome["assertions"] if row["expected"]["op"] == "database"]
    assert not outcome["ok"] and outcome["visits"] == [101, 102]
    assert [(row["visit"], row["status"]) for row in rows] == [(1, "passed"), (2, "failed")]


def visit_scoped_plan():
    plan = {**fresh_plan(), "restart": True}
    plan["steps"].insert(0, {"op": "click", "selector": "#create-identity", "visit": 1})
    plan["steps"].append({"op": "visible", "selector": "#saved-identity", "visit": 2})
    plan["database_check"]["after_step"] = 2
    return plan


def test_first_launch_and_restart_keep_original_step_numbers(tmp_path, monkeypatch, transport):
    events = transport(after=[("app", '{"theme":"dark"}')])
    monkeypatch.setattr(installed_delivery, "read_installed_screenshot", lambda *_: b"captured")
    plan = visit_scoped_plan()
    outcome = exercise(tmp_path, plan)
    rows = outcome["assertions"]
    assert outcome["ok"] and outcome["visits"] == [101, 102]
    assert events.count(("locate", "#create-identity")) == 1
    assert events.count(("locate", "#saved-identity")) == 1
    assert [(row["visit"], row["step"], row["status"]) for row in rows] == [
        (1, 1, "passed"), (1, 2, "passed"), (1, 3, "passed"), (1, 5, "passed"),
        (2, 2, "passed"), (2, 3, "passed"), (2, 4, "passed"), (2, 5, "passed"),
    ]
    assert installed_delivery.isolated_assertions_match(tmp_path, rows, plan)
    assert not installed_delivery.isolated_assertions_match(tmp_path, rows[:-2] + rows[-1:], plan)
    replayed_first_launch = {**rows[0], "visit": 2}
    assert not installed_delivery.isolated_assertions_match(tmp_path, rows[:4] + [replayed_first_launch] + rows[4:], plan)


def test_blocked_install_preserves_only_applicable_unreached_steps(tmp_path, monkeypatch):
    monkeypatch.setattr(installed_delivery, "platform", "linux")
    log = EventLog(tmp_path/"run")
    try:
        service = installed_service(tmp_path, log)
        outcome = service.verify({"candidate": "fixture", "plan": visit_scoped_plan()})
        rows = service.inspect({"receipt": outcome["receipt"], "index": 4})["assertions"]
        assert outcome["kind"] == "blocked" and outcome["total"] == 8
        assert [(row["visit"], row["step"]) for row in rows] == [(2, 2), (2, 3), (2, 4), (2, 5)]
        assert all(row["status"] == "unreached" and not row["image_available"] for row in rows)
    finally:
        log.close()


@pytest.mark.parametrize("bad_visit", [True, "1", 0, 3, None])
def test_plan_rejects_invalid_visit_selector(bad_visit):
    plan = visit_scoped_plan()
    plan["steps"][0]["visit"] = bad_visit
    with pytest.raises(ValueError, match="visit"):
        installed_delivery.validate_installed_plan(plan, isolated=True)


def test_restart_step_and_database_click_must_apply_when_required():
    plan = visit_scoped_plan()
    with pytest.raises(ValueError, match="restart"):
        installed_delivery.validate_installed_plan({**plan, "restart": False})
    plan["database_check"]["after_step"] = 1
    with pytest.raises(ValueError, match="database_check.after_step"):
        installed_delivery.validate_installed_plan(plan, isolated=True)


def test_scoped_formal_plan_still_asserts_each_visit():
    plan = visit_scoped_plan()
    plan["steps"][2]["visit"] = 2
    with pytest.raises(ValueError, match="断言"):
        installed_delivery.validate_installed_plan(plan, isolated=True)


def test_database_predicate_binds_values_with_sql_punctuation(tmp_path, transport):
    row_key = "app' OR 'any'='any"
    transport(after=[("app", '{"theme":"light"}'), (row_key, '{"theme":"dark"}')])
    plan = fresh_plan()
    plan["database_check"]["where"] = {"key": row_key}
    assert exercise(tmp_path, plan)["ok"]


@pytest.mark.parametrize(("value", "rows", "expected"), [
    ("dark", None, "应用还没有创建 SQLite 文件"),
    ("dark", [("app", '{"theme":"light"}')], "light"),
    (True, [("app", '{"theme":1}')], 1),
    (None, [("app", "{}")], "JSON 值缺少指定字段"),
    ("dark", [("app", '{"theme":"dark"}'), ("app", '{"theme":"dark"}')], "数据库未找到唯一匹配行"),
])
def test_no_database_or_wrong_typed_value_is_failed(tmp_path, transport, value, rows, expected):
    transport(after=rows)
    outcome = exercise(tmp_path, fresh_plan(value))
    db_row = outcome["assertions"][-1]
    assert not outcome["ok"] and db_row["status"] == "failed"
    after = db_row["actual"]["after"]
    assert after.get("actual", after.get("problem")) == expected


@pytest.mark.parametrize("mode", ["failed_click", "corrupt", "wal"])
def test_failed_action_or_unverifiable_storage_cannot_pass(tmp_path, transport, mode):
    transport(after=[("app", '{"theme":"dark"}')], **{mode: True})
    outcome = exercise(tmp_path, fresh_plan())
    db_row = outcome["assertions"][-1]
    assert not outcome["ok"]
    if mode == "failed_click":
        assert db_row["status"] == "unreached" and "after" not in db_row["actual"]
    else:
        assert db_row["status"] == "failed" and "error" in db_row["actual"]


@pytest.mark.parametrize("invalid", ["seed", "selectors", "sql", "typed"])
def test_invalid_fresh_plan_is_rejected_before_install(tmp_path, monkeypatch, invalid):
    plan = fresh_plan()
    if invalid == "seed":
        plan["seed"] = [{"table": "settings", "values": {"key": "app"}}]
    elif invalid == "selectors":
        plan["database_check"]["after_step"] = 2
    elif invalid == "sql":
        plan["database_check"]["table"] = '"settings"; attach'
    else:
        plan["database_check"]["equals"] = {"theme": "dark"}
    monkeypatch.setattr(installed_delivery, "run", lambda *_args, **_kwargs: pytest.fail("unexpected install"))
    log = EventLog(tmp_path/"run")
    try:
        service = installed_service(tmp_path, log)
        with pytest.raises(ValueError):
            service.verify({"candidate": "fixture", "plan": plan})
        assert not log.query(type="installed_case")
    finally:
        log.close()
