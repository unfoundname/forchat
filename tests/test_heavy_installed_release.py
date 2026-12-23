"""A registered desktop project cannot publish a source-only Heavy PASS."""
import json
from hashlib import sha256
from pathlib import Path, PureWindowsPath

import pytest
from heavy_topology_fixtures import legacy_heavy, nested_heavy
from test_installed_guest import _record
from test_required_review import report, spawn
from test_worker_workflow_contracts import _workflow

from forchat import (
    heavy_installed_release,
    installed_controller,
    installed_delivery,
    project_task_review,
    run_runtime,
)
from forchat.installed_binding import pin_workbench_registration, register
from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import SessionStore
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

_PACKAGE = {"command": ["node", "scripts/package.mjs"], "output": "release/Setup.exe",
            "portable_input": "release/Setup.zip", "extractor": "7za.exe"}
_PACKAGE_BYTES = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0offline installer fixture"


@pytest.fixture
def setup_heavy(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "docs").mkdir()
    (source / "docs/surface.json").write_text('{"items":["read"]}', encoding="utf8")
    (source / "candidate.txt").write_text("ready", encoding="utf8")
    (source / "verify.py").write_text("assert True", encoding="utf8")
    (source / "reference.txt").write_text("fixed", encoding="utf8")
    (source / ".gitignore").write_text("/release/\n", encoding="utf8")
    initialize_snapshot_repository(source)
    profile = tmp_path / "profile"
    metadata = tmp_path / "adapter"
    metadata.mkdir()
    (metadata / "installer.py").write_text("raise AssertionError('must not install')", encoding="utf8")
    (metadata / "7za.exe").write_bytes(b"registered test extractor")
    config = metadata / "config.json"
    config.write_text(json.dumps({"project_id": "default", "workspace": str(source), "adapter": "installer.py",
                                  "exe": "App.exe", "database": "state.db", "write_roots": ["."],
                                  "adapter_helpers": ["7za.exe"], "workbench_package": _PACKAGE}), encoding="utf8")
    register(profile, config)
    directory = tmp_path / "runs" / "heavy-test"
    directory.mkdir(parents=True)
    return source, profile, directory, legacy_heavy()


def _workbench_package(runtime, profile, *, wrong_verify=False, omit_inspection=False, include_manifest=False,
                       root_checkout=False):
    pin_workbench_registration(runtime.dir, (profile, "default"))
    source = runtime.workspace.root
    checkout = source if root_checkout else source / ".worktrees" / runtime.dir.name / "workbench"
    installer = checkout / _PACKAGE["output"]
    installer.parent.mkdir(parents=True)
    package_bytes = _PACKAGE_BYTES
    installer.write_bytes(package_bytes)
    digest = sha256(package_bytes).hexdigest()
    commit = GitWorktreeFactory.revision(source)
    output = installer.relative_to(source).as_posix()
    owner = "n001-root" if root_checkout else "workbench"
    call = {"worker_id": owner, "delivery": 1, "tool_call_id": "pack", "call_ts": 1}
    if not omit_inspection:
        argv = json.dumps(_PACKAGE["command"], separators=(",", ":"))
        extra = {}
        if include_manifest:
            renderer = "resources/app/out/renderer/index.html"
            data = json.dumps({"source_commit": commit, "installer_sha256": digest,
                               "installer_output": _PACKAGE["output"], "renderer_entry": renderer,
                               "payload": {"App.exe": "a" * 64, renderer: "b" * 64}}).encode()
            fingerprint = sha256(data).hexdigest()
            manifest = runtime.log.artifact(f"workbench-installation-{fingerprint}.json", data)
            extra["installer_manifest"] = {"path": manifest, "sha256": fingerprint}
        runtime.log.append("command_observations", **call, accepted_command={"case": "package",
                           "checkout": str(checkout), "source_commit": commit, "owner": "owner:build",
                           "command_sha256": sha256(argv.encode()).hexdigest(), "outputs": [_PACKAGE["output"]]},
                           inspected_installer={_PACKAGE["output"]: digest}, **extra)
    runtime.log.append("acceptance_case_passed", **call, case="package", source_commit=commit,
                       outputs={output: digest}, exit_code=0)
    runtime.log.append("acceptance_case_passed", worker_id=owner, delivery=1,
                       case="verify", inputs={output: "f" * 64 if wrong_verify else digest}, exit_code=0)
    return installer, digest


def _install_run_link(profile, directory, project_id, run_id):
    store = SessionStore(profile)
    session = store.create("Installed delivery", project_id)
    store.attach_run(session["id"], run_id)
    target = directory.parent / run_id
    target.mkdir()
    (target / "installed-project.json").write_text("{}", encoding="utf8")


def _script():
    scope = {"checks": [{"script": "verify.py"}], "candidate_files": ["candidate.txt"],
             "baseline_files": ["reference.txt"]}
    incomplete = {"verdict": "FAIL", "summary": "Source accepted, installation pending.",
                  "unresolved": ["Native startup"],
                  "blocker": {"reason": "No Windows receipt", "resume_when": "Isolated runner available",
                              "evidence_quote": "当前候选缺少已授权隔离 Windows 的安装和首启回执"}}
    return TemplateResponder({
        "root": [tool_chunks([("write_contract", {"key": "public", "content": "Read the candidate.",
                                                  "covers": ["read"]})]),
                 tool_chunks([("spawn", {"template": "final_verify", "task": "Check the candidate.",
                                         "check_scope": scope, "wait": True})]),
                 report(), tool_chunks([("report", incomplete)])],
        "final_verify": [spawn("code_reviewer"), tool_chunks([("run_checks", {})]), report()],
        "code_reviewer": [tool_chunks([("read", {"path": "candidate.txt"})]), report()],
    })


@pytest.mark.parametrize("same_project_receipt", [False, True])
def test_registered_heavy_root_requires_current_isolated_windows_evidence(setup_heavy, monkeypatch, same_project_receipt):
    source, profile, directory, definition = setup_heavy
    heavy_installed_release.pin_installed_release(directory, definition, (profile, "default"))
    store = SessionStore(profile)
    other = store.create_project("Other project")
    for project_id, run_id in ((other["id"], "installed-other"), ("default", "installed-owned")):
        if project_id == "default" and not same_project_receipt:
            continue
        _install_run_link(profile, directory, project_id, run_id)

    calls = []
    real_verify = heavy_installed_release.installed_evidence_problem

    def verify(runs, requirement, commit, *, installer_sha256):
        calls.append((runs, requirement["project_id"], requirement["installed_run_id"], commit, installer_sha256))
        return real_verify(runs, requirement, commit, installer_sha256=installer_sha256)

    monkeypatch.setattr(heavy_installed_release, "installed_evidence_problem", verify)
    runtime = Runtime(definition, FakeProvider(_script()), directory, workspace=RunWorkspace.at(source), external_tools=build())
    try:
        _, digest = _workbench_package(runtime, profile)
        heavy_installed_release.attach_installed_release(runtime)
        assert "smoke" in runtime.wf.workers["workbench"].owner_stages["owner:build"]
        root = runtime.start("Check the release.")
        assert runtime.workers["n002-final_verify"].report.verdict == "PASS"
        assert root.report.verdict == "FAIL"
        rejected, = runtime.log.query(type="report_rejected", worker_id=root.id)
        assert rejected["reason"] == "root_signoff" and "隔离 Windows" in rejected["error"]
        assert not runtime.log.query(type="installed_release_verified")
        expected = [(directory.parent, "default", "installed-owned", GitWorktreeFactory.revision(source), digest)]
        assert calls == (expected if same_project_receipt else [])
    finally:
        runtime.log.close()


@pytest.mark.parametrize("difference", ["same-commit-rebuild", "verify-hash", "unsigned-package", "legacy"])
def test_rejects_different_or_unproven_workbench_package(setup_heavy, monkeypatch, difference):
    source, profile, directory, definition = setup_heavy
    heavy_installed_release.pin_installed_release(directory, definition, (profile, "default"))
    _install_run_link(profile, directory, "default", "installed-owned")
    runtime = Runtime(definition, FakeProvider(_script()), directory, workspace=RunWorkspace.at(source), external_tools=build())
    checked = []
    rebuilt_digest = sha256(b"rebuilt from identical source").hexdigest()

    def verify(_runs, _requirement, _commit, *, installer_sha256):
        checked.append(installer_sha256)
        return "已经试装的安装器不是本轮对应的安装器" if installer_sha256 != rebuilt_digest else None

    monkeypatch.setattr(heavy_installed_release, "installed_evidence_problem", verify)
    try:
        digest = None
        if difference != "legacy":
            _, digest = _workbench_package(runtime, profile, wrong_verify=difference == "verify-hash",
                                           omit_inspection=difference == "unsigned-package")
        heavy_installed_release.attach_installed_release(runtime)
        root = runtime.start("Check the release.")
        assert root.report.verdict == "FAIL"
        assert checked == ([digest] if difference == "same-commit-rebuild" else [])
        assert not runtime.log.query(type="installed_release_verified")
    finally:
        runtime.log.close()


def test_exact_package_is_rechecked_before_publication(setup_heavy, monkeypatch):
    source, profile, directory, definition = setup_heavy
    heavy_installed_release.pin_installed_release(directory, definition, (profile, "default"))
    _install_run_link(profile, directory, "default", "installed-owned")
    runtime = Runtime(definition, FakeProvider(_script()), directory, workspace=RunWorkspace.at(source), external_tools=build())
    try:
        installer, digest = _workbench_package(runtime, profile)
        monkeypatch.setattr(heavy_installed_release, "installed_evidence_problem",
                            lambda _runs, _req, _commit, *, installer_sha256: None if installer_sha256 == digest else "换包")
        heavy_installed_release.attach_installed_release(runtime)
        root = runtime.start("Check the release.")
        assert root.report.verdict == "PASS"
        signed, = runtime.log.query(type="installed_release_verified")
        assert signed["installer_sha256"] == digest
        root_view = {"id": root.id, "delivery": root.delivery}
        heavy_installed_release.require_installed_release(directory, definition, root_view)
        installer.write_bytes(b"modified after native signoff")
        with pytest.raises(ValueError, match="与本轮验包摘要不一致"):
            heavy_installed_release.require_installed_release(directory, definition, root_view)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("topology", ["legacy", "nested", "direct"])
def test_heavy_reviewer_exercises_same_workbench_installer_before_publication(setup_heavy, monkeypatch, topology):
    source, profile, directory, definition = setup_heavy
    combined = topology != "legacy"
    reviewer_template = "final_verify" if combined else "installed_verify"
    if topology == "nested":
        definition = nested_heavy()
    elif topology == "direct":
        definition = _workflow("heavy")
    config = profile.parent / "adapter/config.json"
    settings = json.loads(config.read_text(encoding="utf8"))
    ssh = {
        "host": "test.invalid", "username": "reviewer",
        "identityFile": str(config.with_name("offline-test-identity")),
        "knownHostsFile": str(config.with_name("offline-test-hosts")),
        "controllerPath": r"C:\ForChat\offline-controller.cmd",
    }
    config.write_text(json.dumps({**settings, "isolated_windows_executor": "offline-test-guest",
                                  "isolated_windows_ssh": ssh}), encoding="utf8")
    config.with_name("installer.py").write_text(
        "def freeze_for(*args):\n    raise AssertionError('must not rebuild')\n"
        "def typecheck_for(*args):\n    raise AssertionError('must not rebuild for test')\n",
        encoding="utf8",
    )
    register(profile, config)
    heavy_installed_release.pin_installed_release(directory, definition, (profile, "default"))

    plan = {"case": "restart-installed-app", "restart": True, "steps": [
        {"op": "click", "role": "button", "name": "Preferences"},
        {"op": "visible", "role": "heading", "name": "Preferences"},
    ]}
    commit = GitWorktreeFactory.revision(source)
    digest = sha256(_PACKAGE_BYTES).hexdigest()
    candidate = f"{commit[:12]}-{digest[:16]}"
    requests = []

    def offline_guest(settings, request, capture):
        assert settings == ssh
        requests.append(request)
        manifest = request["manifest"]
        assert Path(manifest["installer"]).read_bytes() == _PACKAGE_BYTES
        measurement = _record(PureWindowsPath(r"C:\OfflineGuest\execution"), request["exe"],
                              request["database"], manifest, request["plan"], capture)
        return {"proof": {"request": request["identity"], "guest_id": "offline-fixture-guest",
                          "platform": "win32", "destroyed": True},
                "measurement": measurement}

    monkeypatch.setattr(installed_controller, "exercise_over_ssh", offline_guest)
    monkeypatch.setattr(installed_delivery, "exercise_installer",
                        lambda *_: pytest.fail("same-run reviewer attempted a real local install"))
    responder = _script()
    installed_steps = [
        tool_chunks([("freeze_installer", {})]),
        tool_chunks([("verify_installed", {"candidate": candidate, "plan": plan})]),
        report(),
    ]
    if topology == "nested":
        responder.table["delivery_lead"] = [responder.table["root"][1], report()]
        responder.table["root"][1] = spawn("delivery_lead")
    if combined:
        responder.table[reviewer_template].extend(installed_steps)
    else:
        responder.table["root"].insert(1, spawn(reviewer_template))
        responder.table[reviewer_template] = installed_steps
    runtime = Runtime(definition, FakeProvider(responder), directory, workspace=RunWorkspace.at(source),
                      external_tools=build(), remote_executor=lambda *_: pytest.fail("unexpected transport"))
    transfers = []

    def run_source_reviewer_in_fixture(worker, resume):
        assert worker.template != reviewer_template
        transfers.append(worker.template)
        runtime._run_worker(worker, resume, run_hooks=resume is None)

    monkeypatch.setattr(runtime, "_run_remote_worker", run_source_reviewer_in_fixture)
    try:
        heavy_installed_release.attach_installed_release(runtime)
        assert "须等待当前整合提交" in runtime.additional_dispatch_check(reviewer_template)
        installer, installed_digest = _workbench_package(runtime, profile, include_manifest=True,
                                                          root_checkout=topology == "direct")
        assert installed_digest == digest
        assert runtime.additional_dispatch_check(reviewer_template) is None
        build_template = definition.entry if topology == "direct" else "workbench"
        configured_stages = definition.workers[build_template].owner_stages["owner:build"]
        assert "smoke" in configured_stages
        assert runtime.wf.workers[build_template].owner_stages["owner:build"] == {
            name: dependencies for name, dependencies in configured_stages.items() if name != "smoke"
        }
        root = runtime.start("Check the installed release.")
        assert root.report.verdict == "PASS"
        assert transfers == ["code_reviewer"]
        reviewer, = [worker for worker in runtime.workers.values() if worker.template == reviewer_template]
        parent = runtime.workers[reviewer.parent_id]
        assert (parent.parent_id == root.id if topology == "nested" else parent.id == root.id)
        assert reviewer.report.verdict == "PASS"
        if combined:
            assert runtime.log.query(type="report_rejected", worker_id=reviewer.id)[0]["reason"] == "installed_receipt"
        observed, = requests
        assert observed["plan"] == plan
        assert observed["identity"]["source_commit"] == commit
        assert observed["identity"]["installer_sha256"] == digest
        assert observed["identity"]["run_id"] == directory.name

        frozen, = runtime.log.query(type="installer_frozen")
        case, = runtime.log.query(type="installed_case")
        signed, = runtime.log.query(type="installed_release_verified")
        assert all(event["worker_id"] == reviewer.id and event["delivery"] == reviewer.delivery
                   for event in (frozen, case))
        assert signed["installed_run_id"] == directory.name
        assert (signed["reviewer_id"], signed["reviewer_delivery"]) == (reviewer.id, reviewer.delivery)
        assert signed["installer_sha256"] == digest == case["installer_sha256"]
        assert case["isolated_windows"]["request"] == observed["identity"]
        assert Path(frozen["manifest"]["installer"]) == directory / "artifacts" / f"installer-{digest}.exe"
        assert Path(frozen["manifest"]["installer"]).read_bytes() == installer.read_bytes()

        attacker = root if combined else next(worker for worker in runtime.workers.values()
                                              if worker.template == "final_verify")
        from forchat.isolation import workspace_scope

        images = directory / "review-workspace"
        images.mkdir()
        with runtime.worker_context(attacker.id), workspace_scope(images):
            details = json.loads(runtime.external["inspect_acceptance"][1](json.dumps({"receipt": case["receipt"]})))
            assert details["ok"] is True and details["total"] == 4
            output = runtime.external["inspect_acceptance"][1](json.dumps({"receipt": case["receipt"], "image": True}))
            image = Path(output.removeprefix("@@IMAGE:").removesuffix("@@"))
            assert image.is_relative_to(images) and image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        with runtime.worker_context(attacker.id):
            assert "只授权给本轮独立安装验收实例" in runtime.external["freeze_installer"][1]("{}")
            assert "只授权给本轮独立安装验收实例" in runtime.external["verify_installed"][1](
                json.dumps({"candidate": candidate, "plan": plan}),
            )
        assert runtime.log.query(type="installer_frozen") == [frozen]
        assert runtime.log.query(type="installed_case") == [case]
        assert len(requests) == 1

        root_view = {"id": root.id, "delivery": root.delivery}
        heavy_installed_release.require_installed_release(directory, definition, root_view)
        receipt = directory / case["path"]
        original = receipt.read_bytes()
        receipt.write_bytes(original + b"\n")
        with pytest.raises(ValueError, match="回执内容已变化"):
            heavy_installed_release.require_installed_release(directory, definition, root_view)
        receipt.write_bytes(original)

        owner = root.id if topology == "direct" else "workbench"
        runtime.log.append("acceptance_case_failed", worker_id=owner, delivery=2, case="verify",
                           inputs={installer.relative_to(source).as_posix(): digest}, exit_code=1)
        with pytest.raises(ValueError, match="缺少同一整合提交的 Workbench 打包与验包回执"):
            heavy_installed_release.require_installed_release(directory, definition, root_view)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("untracked_evidence", [False, True])
def test_stage_workbench_package_without_rebuilding_and_reject_tampered_manifest(setup_heavy, untracked_evidence):
    source, profile, directory, definition = setup_heavy
    if untracked_evidence:
        (source / ".git/info/exclude").write_text("release/\n", encoding="utf8")
        trees = source / ".worktrees" / directory.name
        GitWorktreeFactory(source, trees).ensure_slice(trees / "workbench", source)
        (source / "untracked-evidence.png").write_bytes(b"observed")
        with pytest.raises(ValueError, match="安装验收须使用已提交"):
            heavy_installed_release._committed_candidate(source)
    config = profile.parent / "adapter/config.json"
    runtime = Runtime(definition, FakeProvider([]), directory, workspace=RunWorkspace.at(source), external_tools=build())
    try:
        installer, digest = _workbench_package(runtime, profile, include_manifest=True)
    finally:
        runtime.log.close()

    settings = json.loads(config.read_text(encoding="utf8"))
    config.write_text(json.dumps({**settings, "isolated_windows_executor": "disposable-windows"}), encoding="utf8")
    register(profile, config)
    first = directory.parent / "installed-reviewed"
    first.mkdir()
    manifest, workspace = heavy_installed_release.stage_workbench_installation(directory, first, profile, "default")
    assert workspace == source
    assert manifest["installer"] == str(first / "artifacts" / installer.name)
    assert manifest["installer_sha256"] == digest
    assert (first / "artifacts" / installer.name).read_bytes() == installer.read_bytes()

    proof = next((directory / "artifacts").glob("workbench-installation-*.json"))
    proof.write_bytes(proof.read_bytes() + b"\n")
    second = directory.parent / "installed-untrusted"
    second.mkdir()
    with pytest.raises(ValueError, match="字节与宿主摘要不匹配"):
        heavy_installed_release.stage_workbench_installation(directory, second, profile, "default")
    assert not (second / "artifacts").exists()


def test_candidate_accepts_git_registered_worktrees_but_keeps_source_dirty_check(setup_heavy):
    source, _, directory, _ = setup_heavy
    (source / ".git/info/exclude").write_text("", encoding="utf8")
    worktrees = source / ".worktrees" / directory.name
    factory = GitWorktreeFactory(source, worktrees)
    factory("workbench")
    assert heavy_installed_release._committed_candidate(source) == GitWorktreeFactory.revision(source)

    unknown = worktrees / "unexpected.txt"
    unknown.write_text("untracked", encoding="utf8")
    with pytest.raises(ValueError, match="已提交"):
        heavy_installed_release._committed_candidate(source)
    unknown.unlink()
    (source / "candidate.txt").write_text("changed", encoding="utf8")
    with pytest.raises(ValueError, match="已提交"):
        heavy_installed_release._committed_candidate(source)


def test_candidate_allows_only_verified_scratch_receipt_images(setup_heavy):
    source, _, _, _ = setup_heavy
    scratch = source / ".forchat-sandbox-tmp" / "receipt-images"
    scratch.mkdir(parents=True)
    png = b"\x89PNG\r\n\x1a\n" + b"actual capture fixture"
    image = scratch / (sha256(png).hexdigest() + ".png")
    image.write_bytes(png)
    assert heavy_installed_release._committed_candidate(source) == GitWorktreeFactory.revision(source)

    image.write_bytes(png + b"changed")
    with pytest.raises(ValueError, match="已提交"):
        heavy_installed_release._committed_candidate(source)
    image.write_bytes(png)
    (source / ".forchat-sandbox-tmp" / "app.ts").write_text("source changes", encoding="utf8")
    with pytest.raises(ValueError, match="已提交"):
        heavy_installed_release._committed_candidate(source)


def test_candidate_distinguishes_tracked_file_backups_from_new_project_files(setup_heavy):
    source, _, _, _ = setup_heavy
    backups = source / ".forchat-backups"
    backups.mkdir()
    (backups / "candidate.txt").write_text("prior content", encoding="utf8")
    assert heavy_installed_release._committed_candidate(source) == GitWorktreeFactory.revision(source)

    (source / "additional.ts").write_text("untracked", encoding="utf8")
    (backups / "additional.ts").write_text("untracked backup", encoding="utf8")
    with pytest.raises(ValueError, match="已提交"):
        heavy_installed_release._committed_candidate(source)


def test_legacy_source_only_pass_cannot_publish_with_a_frozen_install_requirement(setup_heavy, monkeypatch):
    source, profile, directory, definition = setup_heavy
    runtime = Runtime(definition, FakeProvider(_script()), directory, workspace=RunWorkspace.at(source), external_tools=build())
    monkeypatch.setattr(project_task_review, "load_definition", lambda *_args, **_kwargs: definition)
    try:
        assert runtime.start("Check the release.").report.verdict == "PASS"
        assert project_task_review.reviewed_candidate(directory)[0] == "n002-final_verify"
        heavy_installed_release.pin_installed_release(directory, definition, (profile, "default"))
        with pytest.raises(ValueError, match="保留上次验收版本"):
            project_task_review.reviewed_candidate(directory)
    finally:
        runtime.log.close()


@pytest.mark.parametrize("part", ["frontend", "delivery", "frontend_recheck", None])
def test_only_complete_registered_desktop_runs_freeze_the_gate(setup_heavy, part):
    source, profile, directory, definition = setup_heavy
    if part is None:
        project_memory = (profile, "unregistered")
    else:
        project_memory = (profile, "default")
        definition = definition.select_part(part)
    heavy_installed_release.pin_installed_release(directory, definition, project_memory)
    assert not list(directory.iterdir())


def test_manager_pins_and_restores_the_installed_release_guard(setup_heavy, monkeypatch):
    source, profile, directory, definition = setup_heavy
    package = definition.base_dir / "workflow.json"
    manager = RunManager(directory.parent, package.parent.parent, lambda: FakeProvider([]))
    monkeypatch.setattr(run_runtime, "require_heavy_balance", lambda _name: None)
    monkeypatch.setattr(manager, "_add_run", lambda _ticket: "queued")
    started = manager.start_prepared(package, source, "Check the release.", "managed", worktrees=False,
                                     project_memory=(profile, "default"), pinned_definition=definition)
    runtime = manager._runtimes[started["id"]]
    assert runtime.root_pass_guard is not None
    runtime.release_execution_reservation()
    runtime.log.close()
    restored = manager._build_runtime(definition, runtime.dir, worktrees=False)
    try:
        assert restored.root_pass_guard is not None
        assert not restored.provider.calls
    finally:
        restored.log.close()
