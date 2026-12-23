"""Run reviewer-authored, declarative checks against a locally installed Electron app."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import time
from contextlib import closing, suppress
from pathlib import Path

from . import exec as process
from .env_scrub import clean_environ
from .installed_database import (
    fresh_database_assertion,
    fresh_database_plan,
    fresh_profile_database,
    sample_fresh_database,
    snapshot_profile_database,
)
from .isolation import bound_workspace, current, exec_env, run_job
from .windows_process_image import windows_process_image


def installed_plan_digest(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _without_revision_reason(plan):
    return {name: value for name, value in plan.items() if name != "revision_reason"}


def canonical_installed_plan(plan, reason):
    """Keep audit metadata outside the plan sent to the installer and fingerprinted."""
    if not isinstance(reason, str) or (reason and not reason.strip()):
        raise ValueError("revision_reason 须为有效的说明字符串")
    reason = reason.strip()
    if not isinstance(plan, dict) or "revision_reason" not in plan:
        return plan, reason or None
    nested = plan["revision_reason"]
    if not isinstance(nested, str) or not nested.strip():
        raise ValueError("plan.revision_reason 须为非空的说明字符串")
    nested = nested.strip()
    if reason and reason != nested:
        raise ValueError("顶层 revision_reason 与 plan.revision_reason 不一致")
    return _without_revision_reason(plan), reason or nested


def historical_installed_plan_matches(plan, recorded_digest, current_digest):
    """Compare an older receipt after first verifying its unchanged journaled plan."""
    return (isinstance(plan, dict) and "revision_reason" in plan
            and installed_plan_digest(plan) == recorded_digest
            and installed_plan_digest(_without_revision_reason(plan)) == current_digest)


def _schema(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
              if re.fullmatch(r"[A-Za-z_]\w*", row[0]) and not row[0].startswith("sqlite_")}
    return {name: [r[1] for r in db.execute(f'PRAGMA table_info("{name}")')] for name in tables}


def _database_report(db, schema, inserted):
    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise ValueError(integrity)
    return {"inserted": inserted, "integrity": integrity, "schema": schema}


def seed_database(db_path: Path, groups: list[dict]) -> dict:
    """Only bound INSERTs into existing application tables in a disposable profile."""
    if not db_path.is_file():
        raise ValueError("应用没有在指定 profile 创建数据库")
    with sqlite3.connect(db_path) as db:
        schema = _schema(db)
        db.execute("PRAGMA foreign_keys=ON")
        total = 0
        for group in groups:
            name, values = group["table"], group["values"]
            count = group.get("repeat", 1)
            if type(count) is not int or count < 1 or total + count > 3000:
                raise ValueError("测试数据总量应在 3000 行以内")
            if name not in schema or not isinstance(values, dict) or not values or not set(values) <= set(schema[name]):
                raise ValueError(f"测试数据的表或列无效：{name}。实际列：{schema.get(name, [])}")
            columns = ",".join('"'+c.replace('"','""')+'"' for c in values)
            marks = ",".join("?" for _ in values)
            for i in range(count):
                args = [v.replace("{i}", str(i)) if isinstance(v, str) else v for v in values.values()]
                db.execute(f'INSERT INTO "{name}" ({columns}) VALUES ({marks})', args)
            total += count
        return _database_report(db, schema, total)


def _probe_schema(profile, relative):
    with suppress(OSError, ValueError, RuntimeError, sqlite3.Error):
        snapshot = snapshot_profile_database(profile, relative)
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(snapshot)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            return _database_report(db, _schema(db), 0)
    return None


def installed_renderer_url(exe: Path, renderer_file: Path | None) -> re.Pattern[str]:
    if renderer_file is None:
        return re.compile("^" + re.escape(exe.parent.as_uri()) + "/resources/app[.]asar/")
    return re.compile("^" + re.escape(renderer_file.as_uri()) + r"(?:#[^\r\n]*)?(?![\s\S])")


def _verified_browser_pid(browser, exe: Path) -> int:
    session = None
    try:
        session = browser.new_browser_cdp_session()
        reply = session.send("SystemInfo.getProcessInfo")
    except Exception as exc:
        raise ValueError("无法从安装窗口的 CDP 取得浏览器进程身份") from exc
    finally:
        if session is not None:
            with suppress(Exception):
                session.detach()
    rows = reply.get("processInfo") if isinstance(reply, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("安装窗口的 CDP 未返回有效进程列表")
    browser_ids = [row.get("id") for row in rows if row.get("type") == "browser"]
    if len(browser_ids) != 1:
        raise ValueError("安装窗口的 CDP 没有唯一的浏览器进程")
    pid = browser_ids[0]
    if type(pid) is not int or not 0 < pid < 2 ** 32:
        raise ValueError("安装窗口的 CDP 未返回有效浏览器 PID")
    actual_image = windows_process_image(pid)
    if not actual_image or not Path(actual_image).is_absolute():
        raise ValueError("Windows 无法核对安装窗口的浏览器可执行文件")
    try:
        expected = exe.resolve(strict=True)
        if expected != exe or not expected.is_file() or Path(actual_image).resolve(strict=True) != expected:
            raise ValueError("安装窗口的浏览器进程与本次安装的可执行文件不一致")
    except OSError as exc:
        raise ValueError("无法解析安装窗口的浏览器可执行文件") from exc
    return pid


def with_installed_window(exe, profile, env, fn, *, renderer_file=None):
    from playwright.sync_api import sync_playwright

    profile.mkdir(exist_ok=True, parents=True)
    portfile = profile / "DevToolsActivePort"
    portfile.unlink(missing_ok=True)
    policy = current()
    if policy and policy.process == "none":
        raise RuntimeError("当前隔离策略未授权启动安装程序窗口")
    child_env = {**exec_env(policy, clean_environ()), **env}
    if policy:
        child_env["FORCHAT_SANDBOX_WORKSPACE"] = str(bound_workspace() or exe.parent)
    for key in ("ELECTRON_RUN_AS_NODE", "ELECTRON_RENDERER_URL"):
        child_env.pop(key, None)
    with (profile.parent / "application.log").open("ab") as log:
        child = process.spawn([str(exe), f"--user-data-dir={profile}", "--remote-debugging-address=127.0.0.1",
                               "--remote-debugging-port=0"], cwd=exe.parent, env=child_env, stdout=log, stderr=log,
                              sandbox=policy is not None, run_job=run_job())
        try:
            deadline = time.monotonic() + 30
            while not portfile.is_file() and time.monotonic() < deadline and child.poll() is None:
                time.sleep(.1)
            port = int(portfile.read_text().splitlines()[0])
            with sync_playwright() as pw:
                browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=20000)
                context = browser.contexts[0]
                page = context.pages[0] if context.pages else context.wait_for_event("page", timeout=15000)
                renderer = installed_renderer_url(exe, renderer_file)
                page.wait_for_url(renderer, timeout=18000)
                page.wait_for_selector("#root > *", timeout=15000)
                page.set_default_timeout(5000)
                try:
                    pid = _verified_browser_pid(browser, exe)
                    if not renderer.match(page.url):
                        raise ValueError("已确认的安装进程未停留在冻结的渲染入口")
                    return fn(page, pid)
                finally:
                    if not page.is_closed():
                        page.close()
        finally:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=8)


ASSERTIONS = {"visible", "hidden", "text", "attr", "count", "viewport", "url", "css", "value", "focused"}
REQUIRED_STEP_OPERANDS = {
    "value": ("attr", "count", "css", "fill", "text", "url", "value"),
    "attr": ("attr", "css"),
    "key": ("press",),
}


def steps_for_visit(steps, visit):
    return [(index, step) for index, step in enumerate(steps, 1) if step.get("visit", visit) == visit]


def validate_installed_plan(plan, *, isolated=False):
    if not isinstance(plan, dict) or not isinstance(plan.get("case"), str) or not plan["case"].strip():
        raise ValueError("plan 必须含用例名称 case")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 60 or any(not isinstance(s, dict) for s in steps):
        raise ValueError("每个场景需要 1–60 个步骤")
    restart = plan.get("restart") is True
    for index, step in enumerate(steps, 1):
        op = step.get("op")
        missing = [name for name, ops in REQUIRED_STEP_OPERANDS.items() if op in ops and step.get(name) is None]
        if missing:
            raise ValueError(f"第 {index} 步 {op} 缺少必填参数 {', '.join(missing)}")
        visit = step.get("visit", 1)
        if type(visit) is not int or visit not in (1, 2):
            raise ValueError("visit 须为整数 1 或 2")
        if visit == 2 and not restart:
            raise ValueError("visit=2 需要 restart=true")
    fresh_check = fresh_database_plan(plan)
    formal = not plan.get("probe", False)
    if formal:
        if not any(step.get("op") == "click" for step in steps):
            raise ValueError("正式场景须有用户操作和可观察断言；探索时用 probe=true")
        if isolated and not restart:
            raise ValueError("独立 Windows 正式场景须启用 restart，以核对安装后启动与复启")
        for visit in (1, 2) if restart else (1,):
            if not any(step.get("op") in ASSERTIONS for _, step in steps_for_visit(steps, visit)):
                raise ValueError(f"第 {visit} 次启动的正式场景须有可观察断言；探索时用 probe=true")
    return steps, fresh_check, formal


def observe(page, step):
    from playwright.sync_api import expect

    op = step["op"]
    if op == "inspect":
        return page.locator("body").aria_snapshot()[:5000]
    if op == "url":
        expect(page).to_have_url(re.compile(step["value"]))
        return page.url
    if op == "press":
        if "selector" not in step and "role" not in step:
            page.keyboard.press(step["key"])
            return step["key"]
    if "selector" in step:
        target = page.locator(step["selector"])
    elif "role" in step:
        target = page.get_by_role(step["role"], name=step.get("name"), exact=step.get("exact", True))
    else:
        raise ValueError("步骤需要 selector 或 role 和 name")
    if op == "click":
        label = target.inner_text()
        target.click()
        return {"clicked":label[:300],"url":page.url}
    elif op == "press":
        target.press(step["key"])
        return step["key"]
    elif op == "fill":
        target.fill(step["value"])
    elif op == "visible":
        expect(target).to_be_visible()
    elif op == "hidden":
        expect(target).to_be_hidden()
        return "hidden"
    elif op == "focused":
        expect(target).to_be_focused()
    elif op == "text":
        expect(target).to_contain_text(step["value"])
    elif op == "attr":
        expect(target).to_have_attribute(step["attr"], step["value"])
        return target.get_attribute(step["attr"])
    elif op == "css":
        expect(target).to_have_css(step["attr"], step["value"])
        return target.evaluate("(el,key)=>getComputedStyle(el).getPropertyValue(key)", step["attr"])
    elif op == "value":
        expect(target).to_have_value(step["value"])
        return target.input_value()
    elif op == "count":
        expect(target).to_have_count(int(step["value"]))
        return target.count()
    elif op == "viewport":
        expect(target).to_be_in_viewport()
        return target.bounding_box()
    else:
        raise ValueError(f"不支持的步骤 {op}")
    return target.inner_text()[:300] if op != "fill" else target.input_value()


def exercise(exe, profile, db_relative, env, plan, capture, *, renderer_file=None):
    """Capture every declared step, including failures and unreached steps."""
    visits = []
    startup_processes = []

    def record_visit(page, pid):
        visits.append(pid)
        startup_processes.append({"pid": pid, "executable": str(exe), "renderer_url": page.url})

    fresh_check = fresh_database_plan(plan)
    db_path = profile / db_relative
    groups = plan.get("seed", [])
    startup_probe = plan.get("probe") is True and not plan.get("restart") and groups == [] and fresh_check is None
    seeded = None
    if fresh_check:
        relative_db = fresh_profile_database(profile, db_relative)
    elif not startup_probe:
        with_installed_window(exe, profile, env, record_visit, renderer_file=renderer_file)
        seeded = seed_database(db_path, groups)
    steps = plan["steps"]
    assertions = []
    failed = False
    database_before = None
    for visit in range(1, 1 + (2 if plan.get("restart") else 1)):
        visit_start = len(assertions)
        visit_steps = steps_for_visit(steps, visit)
        def walk(page, pid):
            nonlocal failed, database_before
            record_visit(page, pid)
            for idx, step in visit_steps:
                row = {"step": idx, "visit": visit, "label": step.get("label", step.get("op", "")),
                       "expected": step, "status": "unreached"}
                assertions.append(row)
                if failed:
                    continue
                try:
                    if fresh_check and visit == 1 and idx == fresh_check["after_step"]:
                        database_before = sample_fresh_database(profile, relative_db, fresh_check)
                        if database_before["matched"]:
                            raise ValueError("点击前 SQLite 已是预期值，无法证明这次操作写入")
                    row["actual"] = observe(page, step)
                    row["status"] = "passed"
                except Exception as exc:
                    row.update(status="failed", actual=str(exc)[:950],
                               screen_text=page.locator("body").inner_text()[:1800])
                    failed = True
                row["url"] = page.url
                try:
                    row["screenshot"] = capture(f"v{visit}-s{idx}.png", page.screenshot(timeout=8000))
                except Exception as exc:
                    row["capture_error"] = str(exc)[:450]
                    row["status"] = "failed"
                    failed = True
        if failed:
            assertions.extend({"step": i, "visit": visit, "expected": s, "status": "unreached"}
                              for i, s in visit_steps)
        else:
            with_installed_window(exe, profile, env, walk, renderer_file=renderer_file)
        if fresh_check:
            row = fresh_database_assertion(fresh_check, steps, visit)
            row["actual"] = {"before": database_before} if visit == 1 else {}
            action = next((step for step in assertions[visit_start:] if step["step"] == fresh_check["after_step"]), None)
            if action is not None and action["status"] == "passed":
                try:
                    database_after = sample_fresh_database(profile, relative_db, fresh_check)
                    row["actual"]["after"] = database_after
                    row["status"] = "passed" if database_after["matched"] else "failed"
                except (OSError, RuntimeError, ValueError) as exc:
                    row["actual"]["error"] = str(exc)[:950]
                    row["status"] = "failed"
            else:
                row["actual"]["problem"] = "未完成 database_check 引用的点击"
            assertions.append(row)
            failed |= row["status"] != "passed"
    if startup_probe:
        seeded = _probe_schema(profile, Path(db_relative))
    result = {"ok": not failed, "assertions": assertions, "database": str(db_path), "visits": visits,
              "startup_processes": startup_processes}
    return {**result, "seed": seeded} if seeded is not None else result
