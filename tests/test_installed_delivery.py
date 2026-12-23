import json
import os
import shutil
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from forchat import installed_delivery
from forchat.installed_checks import installed_renderer_url, seed_database
from forchat.installed_delivery import (
    InstalledDelivery,
    digest,
    freeze_installed_payload,
    freeze_portable_build_payload,
)
from forchat.isolation import ProjectIsolation, isolation_scope, workspace_scope
from forchat.primitives import EventLog
from forchat.primitives.environment import IsolationPolicy


@pytest.fixture(autouse=True)
def simulated_windows(monkeypatch):
    monkeypatch.setattr(installed_delivery, "platform", "win32")


def verify_with_project_isolation(service, args):
    with isolation_scope(ProjectIsolation()), workspace_scope(service.rt.workspace.root.resolve()):
        return service.verify(args)


def installer_fixture(path, payload):
    header = bytearray(64)
    header[:2] = b"MZ"
    header[60:64] = len(header).to_bytes(4, "little")
    path.write_bytes(header + b"PE\0\0" + payload)


@pytest.fixture
def built_portable(tmp_path):
    workspace = tmp_path.resolve()
    stage = workspace / "win-unpacked"
    stage.mkdir()
    exe = "HeavyChat.exe"
    installer_fixture(stage / exe, b"compiled application")
    build_files = {"out/renderer/index.html": b"current renderer", "out/main/index.js": b"current main"}
    mapping = {path: f"resources/app/{path}" for path in build_files}
    members = {exe: (stage / exe).read_bytes(), "resources/app/other.html": b"other page"}
    for source, content in build_files.items():
        target = workspace / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        members[mapping[source]] = content
    for name, content in members.items():
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    archive = workspace / "portable.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        for name, content in members.items():
            zipped.writestr(name, content)
    manifest = {"payload_root": str(stage), "renderer_entry": mapping["out/renderer/index.html"]}
    proof_args = dict(workspace=workspace, archive=archive, archive_sha256=digest(archive), build_to_payload=mapping)
    return manifest, exe, proof_args


def test_portable_payload_matches_current_ordinary_build_outputs(built_portable):
    manifest, exe, args = built_portable
    actual = freeze_portable_build_payload(manifest, exe, **args)
    assert actual == freeze_installed_payload(manifest, exe)
    assert actual["payload"][manifest["renderer_entry"]] == digest(args["workspace"] / "out/renderer/index.html")

    build = args["workspace"] / "out/renderer/index.html"
    build.write_bytes(b"new candidate, old portable package")
    with pytest.raises(ValueError, match="当前构建字节不一致"):
        freeze_portable_build_payload(manifest, exe, **args)


def test_portable_payload_requires_the_real_renderer_and_plain_build_files(built_portable):
    manifest, exe, args = built_portable
    with pytest.raises(ValueError, match="覆盖冻结的应用入口"):
        freeze_portable_build_payload({**manifest, "renderer_entry": "resources/app/other.html"}, exe, **args)

    workspace = args["workspace"]
    os.link(workspace / "out/renderer/index.html", workspace / "renderer-hardlink")
    with pytest.raises(ValueError, match="不是普通文件"):
        freeze_portable_build_payload(manifest, exe, **args)


def test_portable_payload_bounds_expansion_by_real_staging_sizes(built_portable, monkeypatch):
    from forchat import package_binary

    manifest, exe, args = built_portable
    stage = Path(manifest["payload_root"])
    large = stage / "resources/large.dat"
    large.write_bytes(b"X" * 250000)

    def pack(extra=b""):
        with zipfile.ZipFile(args["archive"], "w", compression=zipfile.ZIP_DEFLATED) as z:
            for file in stage.rglob("*"):
                if file.is_file():
                    z.writestr(file.relative_to(stage).as_posix(), file.read_bytes() + (extra if file==large else b""))
        args["archive_sha256"] = digest(args["archive"])

    pack()
    monkeypatch.setattr(package_binary, "_MAX_PACKAGE_BYTES", args["archive"].stat().st_size + 1024)
    frozen = freeze_portable_build_payload(manifest, exe, **args)
    assert frozen["payload"]["resources/large.dat"] == digest(large)
    pack(b"unexpected")
    with pytest.raises(ValueError, match="文件大小不一致"):
        freeze_portable_build_payload(manifest, exe, **args)


def test_portable_payload_rejects_duplicate_member_even_with_matching_archive_digest(built_portable):
    manifest, exe, args = built_portable
    with zipfile.ZipFile(args["archive"], "a") as zipped:
        zipped.writestr(manifest["renderer_entry"].upper(), b"duplicate renderer alias")
    with pytest.raises(ValueError, match="包.*摘要不一致"):
        freeze_portable_build_payload(manifest, exe, **args)
    with pytest.raises(ValueError, match="重复路径"):
        freeze_portable_build_payload(manifest, exe, **{**args, "archive_sha256": digest(args["archive"])})


@pytest.mark.parametrize("filename", ["portable.zip", "portable-renamed.exe"])
def test_rejects_portable_archive_at_freeze_and_before_legacy_install(tmp_path, monkeypatch, filename):
    path = tmp_path / filename
    with zipfile.ZipFile(path, "w") as portable:
        portable.writestr("resources/app/out/renderer/index.html", "portable renderer")
    manifest = {"candidate": "zip", "installer": str(path), "installer_sha256": digest(path), "payload": {}}
    run = tmp_path / "run"
    rt = SimpleNamespace(dir=run, log=EventLog(run), workspace=SimpleNamespace(root=tmp_path))
    service = InstalledDelivery(rt, lambda: manifest, "app.exe", "data.db", {})

    def forbidden(*args, **kwargs):
        pytest.fail("attempted to launch a portable archive")

    monkeypatch.setattr(installed_delivery, "run", forbidden)
    try:
        with pytest.raises(ValueError, match="ZIP"):
            service.freeze({})
        assert not rt.log.query(type="installer_frozen")

        rt.log.append("installer_frozen", manifest=manifest)
        plan = {"case": "launch", "steps": [{"op": "click"}, {"op": "visible"}]}
        result = verify_with_project_isolation(service, {"candidate": "zip", "plan": plan})
        assert not result["ok"] and result["kind"] == "environment" and "ZIP" in result["error"]
        assert "ZIP" in service.signoff_problem()
    finally:
        rt.log.close()


@pytest.mark.parametrize("blocker", ["no policy", "generic policy", "non-Windows", "wrong root", "read only", "no process"])
def test_blocked_install_never_stages_or_starts_the_installer(tmp_path, monkeypatch, blocker):
    setup = tmp_path / "setup.exe"
    installer_fixture(setup, b"frozen Windows package")
    workspace = tmp_path.resolve() / "workspace"
    workspace.mkdir()
    run_dir = tmp_path / "run"
    runtime = SimpleNamespace(dir=run_dir, log=EventLog(run_dir), workspace=SimpleNamespace(root=workspace))
    manifest = {"candidate": "build", "installer": str(setup), "installer_sha256": digest(setup), "payload": {}}
    service = InstalledDelivery(runtime, lambda: manifest, "app.exe", "data.db", {})
    policy = {
        "no policy": None, "generic policy": IsolationPolicy(network="none"),
        "read only": ProjectIsolation(filesystem="read_only"), "no process": ProjectIsolation(process="none"),
    }.get(blocker, ProjectIsolation())
    monkeypatch.setenv("FORCHAT_SANDBOX", "appcontainer")
    if blocker == "non-Windows":
        monkeypatch.setattr(installed_delivery, "platform", "linux")
    bound = tmp_path.resolve() if blocker == "wrong root" else workspace

    def forbidden(*args, **kwargs):
        pytest.fail("blocked installation attempted to stage bytes, start setup, or open a window")

    monkeypatch.setattr(installed_delivery, "run", forbidden)
    monkeypatch.setattr(installed_delivery, "exercise", forbidden)
    monkeypatch.setattr(installed_delivery.shutil, "copyfile", forbidden)
    try:
        service.freeze({})
        plan = {"case": "launch", "steps": [{"op": "click"}, {"op": "visible"}], "restart": True}
        with isolation_scope(policy), workspace_scope(bound):
            result = service.verify({"candidate": "build", "plan": plan})
        assert not result["ok"] and result["kind"] == "blocked" and "试装未执行" in result["error"]
        saved = service.receipt(result["receipt"])
        assert [row["status"] for row in saved["assertions"]] == ["unreached"] * 4
        assert "installed" not in saved and "profile" not in saved
        assert not list(workspace.iterdir())
        assert runtime.log.query(type="installed_case")[0]["kind"] == "blocked"
        assert service.signoff_problem()
    finally:
        runtime.log.close()


def test_fixture_only_inserts_into_real_existing_database(tmp_path):
    db=tmp_path/"data.db"
    with sqlite3.connect(db) as con:
        con.execute("create table items(id text primary key, body text)")
    assert seed_database(db,[{"table":"items","values":{"id":"id-{i}","body":"a'b"},"repeat":3}])["inserted"]==3
    with pytest.raises(ValueError):
        seed_database(db,[{"table":"items;drop table items","values":{"id":"bad"}}])
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from items").fetchone()==(3,)


def test_staged_payload_freezes_runtime_dependencies_before_launch(tmp_path, monkeypatch):
    stage = tmp_path / "win-unpacked"
    stage.mkdir()
    installer_fixture(stage / "app.exe", b"built app")
    renderer = "resources/app/out/renderer/index.html"
    sqlite = "resources/app/node_modules/sql.js/dist/sql-wasm.wasm"
    outputs = {renderer: b"<main>real entry</main>", sqlite: b"sqlite runtime",
               "resources/app/out/preload/index.mjs": b"export {}", "resources/app/out/main/index.js": b"entry"}
    for name, data in outputs.items():
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    setup = tmp_path / "setup.exe"
    installer_fixture(setup, b"test installer")
    build = {"installer": str(setup), "installer_sha256": digest(setup), "candidate": "build",
             "payload_root": str(stage), "renderer_entry": renderer}
    run = tmp_path / "run"
    rt = SimpleNamespace(dir=run, log=EventLog(run), workspace=SimpleNamespace(root=tmp_path))
    service = InstalledDelivery(rt, lambda: build, "app.exe", "heavy.db", {})
    tamper = True
    launched = []

    def install(argv, **kwargs):
        staged_setup = Path(argv[0])
        assert staged_setup.parent.is_relative_to(tmp_path.resolve() / ".forchat-sandbox-tmp" / "installed")
        assert staged_setup != setup and digest(staged_setup) == digest(setup)
        installed = Path(argv[-1].removeprefix("/D="))
        shutil.copytree(stage, installed)
        if tamper:
            (installed / sqlite).write_bytes(b"wrong runtime")
        return SimpleNamespace(returncode=0)

    def exercise(exe, profile, database, env, plan, capture, *, renderer_file):
        assert database == "heavy.db"
        assert renderer_file == exe.parent / renderer
        launched.append(exe)
        return {"ok": True, "assertions": []}

    monkeypatch.setattr(installed_delivery, "run", install)
    monkeypatch.setattr(installed_delivery, "exercise", exercise)
    try:
        delivered = service.freeze({})
        assert delivered["payload_file_count"] == len(outputs) + 1
        assert all(key not in delivered for key in ("payload", "payload_root"))
        assert service.current()["payload"] == {name: digest(stage / name) for name in {"app.exe", *outputs}}
        plan = {"case": "launch", "steps": [{"op": "click"}, {"op": "visible"}]}
        args = {"candidate": "build", "plan": plan}
        failed = verify_with_project_isolation(service, args)
        assert not failed["ok"] and failed["kind"] == "environment" and sqlite in failed["error"] and not launched
        tamper = False
        assert verify_with_project_isolation(service, args)["ok"] and len(launched) == 1

        with pytest.raises(ValueError, match="哈希不一致"):
            freeze_installed_payload({**build, "payload": {sqlite: "a" * 64}}, "app.exe")
        with pytest.raises(ValueError, match="renderer_entry"):
            freeze_installed_payload({key: value for key, value in build.items() if key != "renderer_entry"}, "app.exe")
    finally:
        rt.log.close()


def test_installed_renderer_requires_the_exact_candidate_file(tmp_path):
    installed = tmp_path / "with spaces" / "installed"
    exe = installed / "HeavyChat.exe"
    renderer_file = installed / "resources/app/out/renderer/index.html"
    expected = renderer_file.as_uri()
    unpacked = installed_renderer_url(exe, renderer_file)
    assert unpacked.search(expected)
    assert unpacked.search(expected + "#/chat/example")
    for unexpected in (
        expected + ".bak",
        expected + "?mock=1",
        expected + "\n",
        (renderer_file.parent / "alternate.html").as_uri(),
        (tmp_path / "another-candidate" / "resources/app/out/renderer/index.html").as_uri(),
        "https://localhost/resources/app/out/renderer/index.html",
    ):
        assert not unpacked.search(unexpected)

    asar = (installed / "resources/app.asar").as_uri()
    legacy = installed_renderer_url(exe, None)
    assert legacy.search(asar + "/renderer/index.html")
    assert not legacy.search(asar + ".unpacked/renderer/index.html")
    assert not legacy.search(expected)


@pytest.mark.parametrize("entry", [
    None, "https://localhost/index.html", "resources/app.asar/index.html",
    "resources/app/../index.html", "resources/app/./index.html",
    "resources/app//index.html", "resources/app/index.html:stream",
])
def test_freeze_rejects_renderer_outside_canonical_unpacked_payload(entry):
    with pytest.raises(ValueError, match="相对 HTML 文件路径"):
        installed_delivery.frozen_renderer_entry({"renderer_entry": entry, "payload": {entry: "a" * 64}})


def test_unpacked_renderer_hash_is_verified_and_recheck_uses_the_new_binding(tmp_path, monkeypatch):
    run = tmp_path / "run"
    setup = tmp_path / "setup.exe"
    installer_fixture(setup, b"unchanged installer")
    rt = SimpleNamespace(dir=run, log=EventLog(run), workspace=SimpleNamespace(root=tmp_path))
    entry = "resources/app/out/renderer/index.html"
    manifest = {"candidate": "test-commit", "installer": str(setup), "installer_sha256": digest(setup),
                "renderer_entry": entry, "payload": {}}
    service = InstalledDelivery(rt, lambda: manifest.copy(), "HeavyChat.exe", "heavy.db", {})
    plan = {"case": "launch", "steps": [{"op": "click"}, {"op": "visible"}]}
    args = {"candidate": manifest["candidate"], "plan": plan}
    installed_files = []
    launched = []
    tamper = False

    def install(argv, **kwargs):
        dest = Path(argv[-1].removeprefix("/D="))
        renderer = dest / entry
        renderer.parent.mkdir(parents=True)
        renderer.write_bytes(b"bound renderer")
        installed_files.append(renderer)
        return SimpleNamespace(returncode=0)

    def check(exe, profile, db, env, plan, capture, *, renderer_file):
        assert renderer_file == installed_files[-1].resolve()
        launched.append(renderer_file)
        if tamper:
            renderer_file.write_bytes(b"changed during acceptance")
        return {"ok": True, "assertions": []}

    monkeypatch.setattr(installed_delivery, "run", install)
    monkeypatch.setattr(installed_delivery, "exercise", check)
    try:
        with pytest.raises(ValueError, match="SHA-256"):
            service.freeze({})
        assert not installed_files

        manifest["payload"][entry] = "a" * 64
        service.freeze({})
        failure = verify_with_project_isolation(service, args)
        assert not failure["ok"] and "哈希不匹配" in failure["error"]
        assert not launched

        manifest["payload"][entry] = digest(installed_files[-1])
        service.freeze({})
        tamper = True
        failure = verify_with_project_isolation(service, args)
        assert not failure["ok"] and "验收期间发生变化" in failure["error"]
        assert len(launched) == 1

        tamper = False
        passed = verify_with_project_isolation(service, args)
        assert passed["ok"] and len(launched) == 2
        assert service.signoff_problem() is None
        receipt = service.receipt(passed["receipt"])
        assert receipt["renderer_entry"] == entry and receipt["renderer_entry_sha256"] == manifest["payload"][entry]

        manifest["payload"][entry] = "a" * 64
        service.freeze({})
        assert service.signoff_problem()

        another_entry = "resources/app/out/renderer/configuration.html"
        manifest["renderer_entry"] = another_entry
        manifest["payload"][another_entry] = receipt["renderer_entry_sha256"]
        service.freeze({})
        assert service.signoff_problem()
    finally:
        rt.log.close()


def test_receipt_pages_images_candidate_repair_and_restore(tmp_path,monkeypatch):
    run = tmp_path / "run"
    source = tmp_path / "project"
    source.mkdir()
    setup = tmp_path / "setup.exe"
    installer_fixture(setup, b"candidate 1")
    rt=SimpleNamespace(dir=run,log=EventLog(run),workspace=SimpleNamespace(root=source))
    def build():
        fingerprint=digest(setup)
        return {"candidate":fingerprint,"installer":str(setup),"installer_sha256":fingerprint,"payload":{}}
    svc=InstalledDelivery(rt,build,"app.exe","data.db",{})
    plan={"case":"case","steps":[{"op":"click","name":"open"},{"op":"visible","selector":"main"}]}
    state={"pass":False}
    def run_checks(exe,profile,db,env,plan,capture,*,renderer_file):
        assert renderer_file is None
        shot=capture("s.png",b"test image bytes")
        return {"ok":state["pass"],"assertions":[{"step":1,"expected":plan["steps"][0],"status":"passed",
                "actual":"clicked","screenshot":shot},{"step":2,"expected":plan["steps"][1],
                "status":"passed" if state["pass"] else "failed","actual":"observed","screenshot":shot}]}
    monkeypatch.setattr(installed_delivery,"run",lambda *a,**kw:SimpleNamespace(returncode=0))
    monkeypatch.setattr(installed_delivery,"exercise",run_checks)
    try:
        first=svc.freeze({})["candidate"]
        failure=verify_with_project_isolation(svc,{"candidate":first,"plan":plan})
        assert failure["first_failure"][0]["step"]==2 and svc.signoff_problem()
        assert "observed" in json.dumps(svc.inspect({"receipt":failure["receipt"],"index":1}))
        shot=svc.inspect({"receipt":failure["receipt"],"image":True,"index":1})
        image = Path(shot.removeprefix("@@IMAGE:").removesuffix("@@"))
        assert image.is_relative_to(source / ".forchat-sandbox-tmp" / "receipt-images")
        assert image.read_bytes() == b"test image bytes"
        installer_fixture(setup,b"candidate 2")
        second = svc.freeze({})["candidate"]
        state["pass"] = True
        assert svc.signoff_problem()
        with pytest.raises(ValueError):
            svc.verify({"candidate":first,"plan":plan})
        passed=verify_with_project_isolation(svc,{"candidate":second,"plan":plan})
        assert passed["ok"] and svc.signoff_problem() is None
        restored=InstalledDelivery(rt,build,"app.exe","data.db",{})
        assert restored.signoff_problem() is None
        assert restored.receipt(passed["receipt"])["prior_receipt"]==failure["receipt"]
    finally:
        rt.log.close()


def test_project_start_binds_trusted_installer_and_exposes_report(tmp_path, monkeypatch):
    import time

    from forchat.installed_binding import register
    from forchat.primitives import EventLog
    from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
    from forchat.server_manager import RunManager
    from forchat.tool_bridge import build as tools

    workflows=tmp_path/"workflows"
    package=workflows/"installed-delivery"
    shutil.copytree(Path(__file__).resolve().parents[1]/"examples/workflows/installed-delivery",package)
    target = tmp_path / "target"
    target.mkdir()
    setup = target / "setup.exe"
    installer_fixture(setup, b"frozen test candidate")
    (target/"adapter.py").write_text(
        "from pathlib import Path\nimport hashlib\n"
        "def typecheck_for(ws):return 'ok'\n"
        "def freeze_for(ws,run):\n"
        " assert (ws/'project.txt').read_text()=='current project'\n"
        " f=Path(__file__).with_name('setup.exe');h=hashlib.sha256(f.read_bytes()).hexdigest()\n"
        " return dict(installer=str(f),candidate='v1',installer_sha256=h,payload={})\n",encoding="utf8")
    config = target / "config.json"
    profile = tmp_path / ".sessions"
    config.write_text(json.dumps(dict(project_id="test",workspace="source",adapter="adapter.py",
                                      exe="app.exe",database="data.db",write_roots=["."])),encoding="utf8")
    register(profile,config)
    passed=("report",{"verdict":"PASS","summary":"Validated the scenario"})
    def call(tool,**args):return tool_chunks([(tool,args)])
    plan={"case":"visit","steps":[{"op":"click","name":"open"},{"op":"visible","selector":"main"}]}
    provider=FakeProvider(TemplateResponder({
        "coordinator":[call("freeze_installer"),call("spawn",template="reviewer",task="Verify",wait=True),tool_chunks([passed])],
        "reviewer":[call("verify_installed",candidate="v1",plan=plan),tool_chunks([passed])]
    }))
    def installed_command(*args, **kwargs):
        from forchat.isolation import current
        assert isinstance(current(), ProjectIsolation)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(installed_delivery,"run",installed_command)
    monkeypatch.setattr(installed_delivery,"exercise",lambda exe,profile,db,env,plan,capture,*,renderer_file:dict(ok=True,
        assertions=[dict(step=i,visit=1,expected=s,status="passed",actual="fixture",screenshot=capture("shot.png",b"pixels"))
                    for i,s in enumerate(plan["steps"],1)]))
    rm=RunManager(tmp_path/"runs",workflows,lambda:provider,external_tools_factory=tools)
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "project.txt").write_text("current project",encoding="utf8")
    rm.start_prepared(package/"workflow.json",seed,"Verify the app","installed-test",project_memory=(profile,"test"))
    until=time.monotonic()+15
    while (rm.status("installed-test") or {}).get("alive") and time.monotonic() < until:
        time.sleep(.05)
    assert rm.status("installed-test")["status"]=="done"
    assert rm.artifact_path("installed-test","installed-delivery.html").is_file()
    assert any(e["type"]=="installed_case" and e["ok"] for e in EventLog.iter_existing(tmp_path/"runs/installed-test"))
