"""The demand-driven root owns the release, including when a tool is retried."""

import json
import shutil
from types import SimpleNamespace

import pytest
from test_shared_task_board import _close, _invoke, _publisher, _runtime

from forchat.workflows.delivery.package_commands import package_invocation
from forchat.workflows.workflow_gates import manages_project_commands
from forchat.worktree import git_at, initialize_snapshot_repository


@pytest.mark.parametrize("command", [
    ["npm", "run", "release:win"],
    ["pnpm", "--filter", "desktop", "run", "package:win"],
    "git add scripts/a.mjs; git commit -m 'inspect'; git rev-parse HEAD; npm run release:win",
    'git status && & "C:\\bin\\npm.cmd" run release:win',
    "node --check scripts/release-win.mjs\nnode scripts/release-win.mjs",
    ["npx", "--no-install", "electron-builder", "--win"],
    r"node node_modules\electron-builder\cli.js --win nsis zip --x64 --config electron-builder.yml",
    ["node", "./node_modules/electron-builder/out/cli/cli.js", "--win"],
    ["python", "-m", "PyInstaller", "app.py"],
    ["npm", "run", "dist"],
])
def test_recognizes_archive_production(command):
    assert package_invocation(command)


@pytest.mark.parametrize("command", [
    "npm run release:record", "npm run verify:release", "npm run release:check",
    "npm run build", "node --check scripts/release-win.mjs",
    "node node_modules/electron-builder/cli.js --help", "node scripts/cli.js --win",
    "git commit -m 'fix; npm run release:win'", 'Write-Output "npm run release:win"',
    "Write-Output 'not a command; npm run release:win'", "electron-builder --version",
    "node scripts/release-inspection.mjs", ["node", "--test", "scripts/release-win.mjs"],
])
def test_no_false_positive_on_diagnostics_or_text(command):
    assert not package_invocation(command)


def test_package_alias_cannot_hide_in_a_check_or_a_local_build(tmp_path):
    from test_requirement_plan import _workflow

    from forchat.workflows.delivery.runtime_project_commands import production_command_problem

    rt = SimpleNamespace(wf=_workflow(), _root_id="main", workspace=SimpleNamespace(root=tmp_path))
    worker = SimpleNamespace(id="slice", check_scope=None)
    folder = tmp_path / "desktop"
    folder.mkdir()
    (folder / "package.json").write_text(json.dumps({"scripts": {
        "ship": "npm run compile && npm run native",
        "compile": "vite build", "native": "electron-builder --win", "cycle": "npm run cycle",
        "verify:release": "node tests/build-release.mjs", "postpreview": "npm run ship",
    }}), encoding="utf8")
    for label in ("ship", "preview"):
        args = {"command": ["npm", "run", label], "cwd": "desktop"}
        assert production_command_problem(rt, worker, "bash", args)
    for argv in (["run", "ship"], ["npm", "run", "ship"], ["run", "release:win"]):
        checks = [{"script": "desktop/package.json", "args": argv, "cwd": "desktop"}]
        assert production_command_problem(rt, worker, "run_checks", {"checks": checks})
    for label in ("compile", "verify:release", "cycle"):
        args = {"command": ["npm", "run", label], "cwd": "desktop"}
        assert not production_command_problem(rt, worker, "bash", args)


@pytest.mark.parametrize("role", ["page", "work", "service", "repair"])
def test_no_shipping_through_another_template_or_checks(tmp_path, role):
    rt = _runtime(tmp_path)
    try:
        parent = _publisher(rt)
        worker = rt._create_worker(role, "feature", parent, 1)
        assert manages_project_commands(rt.wf)
        for name in ("bash", "run_checks"):
            rt.external[name] = rt.external[name][0], lambda *a: pytest.fail("must not launch")
        for cmd in (["npm", "run", "release:win"], "git status; npm run release:win"):
            result = _invoke(rt, worker, "bash", command=cmd, background=True)
            assert "主控" in result and "打包" in result
        for who in (parent, worker):
            for entry in ({"script": "npm run release:win"},
                          {"script": "package.json", "args": ["npm", "run", "release:win"]},
                          {"script": "scripts/release-win.mjs"}):
                result = _invoke(rt, who, "run_checks", checks=[{"name": "package", **entry}],
                                 candidate_files=["package.json"])
                assert "打包" in result and "验包" in result
    finally:
        _close(rt)


def test_frozen_delayed_workflows_do_not_opt_in():
    previous = SimpleNamespace(defer_acceptance=True, coordination_only=True, command_after_dispatch=True)
    assert not manages_project_commands(SimpleNamespace(workers={"root": previous}, entry="root"))


def test_routine_commands_are_not_work_cards_or_followups(tmp_path):
    from test_release_notes import ASSIGN, CHECK, END, LINK
    from test_requirement_coordinator import _run
    from test_requirement_driven import _report, _write_and_commit

    card = {"task": "初始化项目、安装依赖、构建、打包和验包", "acceptance_cases": ["发布"]}
    rt, owner = _run(tmp_path, {
        "n001-root": [
            [("dispatch", {"children": [card], "pool": ["work"]})],
            [("dispatch", {"children": [dict(card, task="只整理最终交付报告")]})],
            [ASSIGN],
            [("send", {"worker_id": "n002-work", "message": "只运行 npm run release:win，交回退出码。"})],
            [END],
        ],
        "n002-work": [
            _write_and_commit("notes", {"README.md": LINK, "test_docs.py": "assert True"}),
            [CHECK], [_report("docs")],
        ],
    })
    try:
        assert not rt.log.query(type="board_published")
        assert len(rt.workers) == 2 and rt.workers["n002-work"].delivery == 1
        assert not rt.log.query(type="worker_followup_requested")
        outcomes = [e["result"] for e in rt.log.iter_events("tools")
                    if e["type"] == "tool_result" and e["worker_id"] == owner.id]
        assert sum("由主控" in message for message in outcomes) >= 3
    finally:
        rt.log.close()


@pytest.mark.parametrize("task", [
    "实现安装器的自定义路径选择和卸载流程，交付打包脚本",
    "只修复验包脚本中的路径断言，保留包并用夹具复验。",
    "打包和验包的需求还包括给用户提供一键导出数据的入口",
    "实现最终报告页面和打印预览", "支持 npm ci，修复锁文件",
])
def test_product_requirements_stay_assignable(task):
    from test_requirement_plan import _workflow

    from forchat.workflows.delivery.release_notes import redundant_assignment

    wf = _workflow()
    assert not redundant_assignment(SimpleNamespace(wf=wf), None, wf.workers["work"], task)


@pytest.mark.parametrize(("manager", "folder"), [("npm", "project"), ("npm", "通讯 项目"), ("pnpm", "应用")])
def test_root_can_bootstrap_clean_project_then_fork_before_any_implementation(tmp_path, manager, folder, monkeypatch):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _dispatch

    if not shutil.which(manager):
        pytest.skip(f"requires {manager}")
    monkeypatch.setenv("PNPM_CONFIG_OFFLINE", "true")
    monkeypatch.setenv("npm_config_offline", "true")
    monkeypatch.setenv("COREPACK_ENABLE_NETWORK", "0")
    npm = manager == "npm"
    init = ["npm", "init", "-y"] if npm else ["pnpm", "init"]
    locked = ["npm", "ci"] if npm else ["pnpm", "install", "--frozen-lockfile"]
    lock = "package-lock.json" if npm else "pnpm-lock.yaml"
    partial = ("report", {"verdict": "FAIL", "summary": "Only observing the inherited manifest."})
    rt, owner = _run(tmp_path, {
        "n001-root": [
            [("bash", {"command": ["npm", "init", "app@latest"]})],
            [("bash", {"command": init})],
            [("bash", {"command": [manager, "install", "--offline"]})],
            [("bash", {"command": locked})],
            [("spawn_batch", {"children": [_dispatch("test")], "wait": True})],
            [("bash", {"command": ["npm", "init", "-y"]})],
            [partial],
        ],
        "n002-work": [[("read", {"path": "package.json"})], [partial]],
    }, project_name=folder)
    try:
        root = rt.workspace.root
        results = [r for r in rt.log.query(type="tool_result", worker_id=owner.id) if r["tool"] == "bash"]
        assert [r.get("delivery_command", {}).get("exit_code") for r in results] == [None, 0, 0, 0, None], [
            r["result"][-300:] for r in results]
        assert set(git_at(root, "ls-files", timeout=10).stdout.splitlines()) == {"package.json", lock}
        branch = root / rt.workers["n002-work"].dispatch_preflight["slice_checkout"]
        doc = json.loads((branch / "package.json").read_bytes())
        if npm:
            assert doc["name"] == ("project" if folder == "project" else "app")
        else:
            assert "packageManager" not in doc.get("devEngines", {})
        assert (branch / lock).read_bytes() == (root / lock).read_bytes()
        assert owner.dispatch_preflight["integration_base"] == rt.worktree_factory.revision(root)
        assert not git_at(root, "status", "--porcelain", timeout=10).stdout
    finally:
        rt.log.close()


def test_bootstrap_cannot_overwrite_a_project_or_consume_user_changes(tmp_path):
    rt = _runtime(tmp_path)
    try:
        owner = _publisher(rt)
        folder = rt.workspace.root
        (folder / "package.json").write_text("{}", encoding="utf8")
        git_at(folder, "add", "--", "package.json", timeout=10).check_returncode()
        for argv in (["npm", "init", "-y"], ["npm", "install", "electron"],
                     ["npm", "install", "file:../another"], ["node", "-e", "1"]):
            message = _invoke(rt, owner, "bash", command=argv)
            assert message.startswith("错误"), message
        assert (folder / "package.json").read_bytes() == b"{}"
        assert git_at(folder, "status", "--porcelain", timeout=10).stdout.strip() == "A  package.json"
    finally:
        _close(rt)


@pytest.mark.parametrize(("manager", "locked"), [
    ("npm", ["npm", "ci", "--no-audit", "--no-fund"]),
    ("pnpm", ["pnpm", "install", "--frozen-lockfile"]),
])
def test_plain_install_selects_existing_lock_even_before_dispatch(tmp_path, manager, locked):
    from forchat.workflows.delivery.delivery_commands import DeliveryPlan, delivery_command_problem
    from forchat.workflows.delivery.project_delivery import project_step

    root = tmp_path / "project"
    root.mkdir()
    (root / "package.json").write_text('{"name":"application"}', encoding="utf8")
    lock = "package-lock.json" if manager == "npm" else "pnpm-lock.yaml"
    (root / lock).write_text("{}", encoding="utf8")
    initialize_snapshot_repository(root)
    rt = _runtime(tmp_path)
    try:
        worker = _publisher(rt)
        args = {"command": [manager, "install"]}
        plan = project_step(rt, worker, args, DeliveryPlan(), background=True)
        assert not plan.seed and args["command"] == locked
        assert not delivery_command_problem(rt, worker, args, plan)
        assert plan.commit == rt.worktree_factory.revision(root)
        (root / lock).write_text("changed", encoding="utf8")
        assert delivery_command_problem(rt, worker, {"command": locked}, plan)
    finally:
        _close(rt)


def test_root_build_no_engineer_and_no_declared_script_then_review_same_candidate(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _collect, _dispatch, _report, _scope, _write_and_commit

    result = _report("output")
    scope = _scope("output", "result.txt", "package.py")
    package = ("bash", {"command": ["python", "package.py"], "observe_outputs": ["bundle.zip"]})
    scripts = {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("output")], "wait": True})],
            [_collect("n002-work")],
            [("bash", {"command": ["python", "package.py"], "observe_outputs": ["result.txt"]})],
            [("bash", {"command": ["python", "other.py"]})],
            [package], [package],
            [("run_checks", {"check_scope": scope})], [result],
            [("spawn_batch", {"children": [{"template": "reviewer", "task": "Inspect the result."}], "wait": True})],
            [result],
        ],
        "n002-work": [
            _write_and_commit("output", {
                ".gitignore": "bundle.zip\n",
                "result.txt": "done",
                "package.py": "from pathlib import Path\nPath('bundle.zip').write_bytes(Path('result.txt').read_bytes())\n",
                "test_output.py": "from pathlib import Path\nassert Path('result.txt').read_text() == 'done'\n",
                "other.py": "raise RuntimeError('should never run')",
            }),
            [("run_checks", {"check_scope": scope})], [result],
        ],
        "n003-reviewer": [[("run_checks", {})], [result]],
    }
    rt, owner = _run(tmp_path, scripts)
    try:
        assert owner.report and owner.report.verdict == "PASS"
        assert len(rt.log.query(type="command_outputs_reused")) == 1
        assert len(rt.log.query(type="report_rejected", worker_id=owner.id)) == 1
        assert rt.workers["n003-reviewer"].report.verdict == "PASS"
        assert "bundle.zip" in owner.check_receipt.candidates
        assert owner.check_receipt.candidates == rt.workers["n003-reviewer"].check_receipt.candidates
        assert (rt.workspace.root / "bundle.zip").read_bytes() == b"done"
        assert len([r for r in rt.log.query(type="tool_result") if r.get("delivery_command")]) == 1
    finally:
        rt.log.close()


def test_one_active_package_job_is_shared_and_only_real_exit_is_accepted(tmp_path):
    from test_requirement_coordinator import _run
    from test_requirement_driven import _collect, _dispatch, _report, _scope, _write_and_commit

    cmd = ["python", "package.py"]
    scope = _scope("output", "package.py")
    report = _report("output")
    rt, root = _run(tmp_path, {
        "n001-root": [
            [("spawn_batch", {"children": [_dispatch("output")], "wait": True})],
            [_collect("n002-work")],
            [("bash", {"command": cmd, "background": True}), ("bash", {"command": cmd})],
            [("wait", {"until": "all"})],
            [("report", {"verdict": "FAIL", "summary": "Inspect background delivery."})],
        ],
        "n002-work": [
            _write_and_commit("output", {
                ".gitignore": "bundle.zip\n",
                "package.py": ("from pathlib import Path\nwith Path('bundle.zip').open('ab') as f: f.write(b'once')\n"),
                "test_output.py": "assert True\n",
            }),
            [("run_checks", {"check_scope": scope})],
            [("report", {**report[1], "delivery_commands": [{"command": cmd, "outputs": ["bundle.zip"]}]})],
        ],
    })
    try:
        assert (rt.workspace.root / "bundle.zip").read_bytes() == b"once"
        events = rt.log.query(type="tool_result", worker_id=root.id)
        assert sum(bool(row.get("delivery_command")) for row in events) == 1
        joined, = [r for r in events if r.get("joined_job")]
        assert joined["joined_job"] == rt.log.query(type="background_started")[0]["job_id"]
        assert joined["action_result"] == "pending" and "passed" not in joined
        from forchat.insight_projection import empty_projection, project_event

        state = empty_projection()
        for event in rt.log.iter_events():
            project_event(state, event)
        package, = state["activity"]["rows"][root.id]["packages"]
        assert package["action"] == "passed" and package["commit"] == rt.worktree_factory.revision(rt.workspace.root)
    finally:
        rt.log.close()
