"""Run-owned previews have the same lifetime as the candidate, not its author."""
import json
import re
import shutil
import urllib.request
from contextlib import closing

import pytest
from test_requirement_driven import _report, _responder, _write_and_commit
from test_requirement_plan import _workflow

from forchat.isolation import LocalDevelopment
from forchat.primitives import Runtime, RunWorkspace
from forchat.providers import FakeProvider
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

SERVER = """
import os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path in ('/', '/health') else 404)
        self.end_headers()
        self.wfile.write((Path("app.txt").read_text()+":"+Path(sys.argv[2]).name).encode())

assert os.environ['HOST']=='127.0.0.1'
assert sys.argv[1]==os.environ['PORT'] and sys.argv[2]==os.environ['DATA_DIR']
ThreadingHTTPServer((os.environ['HOST'], int(sys.argv[1])), Handler).serve_forever()
"""
COMMAND = ["python", "serve.py", "{port}", "{data}"]
PREVIEW = {"name": "web", "health": "/health", "instances": 2}


def get(url):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=3) as response:
        return response.read().decode()


def run_case(tmp_path, scripts, observe, *, seed=None):
    project = tmp_path / "project"
    project.mkdir()
    for path, text in (seed or {}).items():
        (project / path).write_text(text, encoding="utf8")
    initialize_snapshot_repository(project, empty=not seed)
    next_call = _responder(scripts)

    def respond(messages):
        observe(rt, messages)
        return next_call(messages)

    rt = Runtime(_workflow(), FakeProvider(respond), tmp_path / "events", isolation=LocalDevelopment(),
                 workspace=RunWorkspace.at(project), external_tools=build(),
                 worktree_factory=GitWorktreeFactory(project, project / ".worktrees/test"))
    with closing(rt.log):
        root = rt.start("Ship a small local app.")
        return rt, root


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git")
def test_coordinator_and_reviewer_share_live_previews_after_owner_returned(tmp_path, monkeypatch):
    monkeypatch.delenv("FORCHAT_WEB_ALLOW_PRIVATE", raising=False)
    check = ("run_checks", {"check_scope": {"candidate_files": ["app.txt", "serve.py"],
                                              "checks": [{"name": "page", "script": "test_page.py"}]}})
    report = _report("page")
    offer = {"command": COMMAND, "preview": PREVIEW}
    start = ("bash", {"command": COMMAND})
    visit = ("browser", {"action": "text", "settle_ms": 0})
    scripts = {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Publish web.", "acceptance_cases": ["page"]}], "wait": True})],
            [start], [start], [check], [visit],
            [("dispatch", {"children": [{"template": "reviewer", "task": "Review."}], "wait": True})], [report]],
        "n002-work": [
            _write_and_commit("publish", {"app.txt": "integrated", "serve.py": SERVER,
                                          "test_page.py": "assert True"}),
            [check], [("report", {**report[1], "delivery_commands": [offer]})]],
        "n003-reviewer": [[("run_checks", {})], [visit], [report]],
    }
    accessed = {}

    def observe(rt, messages):
        worker = re.search(r"你的 worker id 是 (n\d+-\w+)", messages[0]["content"])[1]
        if worker == "n002-work":
            return
        urls = sorted(set(re.findall(r"http://127\.0\.0\.1:\d+/", json.dumps(messages))))
        if not urls:
            return
        assert rt.workers["n002-work"].status == "done"
        assert len(urls) == 2
        assert all(url not in messages[0]["content"] for url in urls)
        if worker == "n003-reviewer":
            notices = [m["content"] for m in messages[1:] if m["role"] == "user"
                       and "托管的真实预览入口" in str(m.get("content"))]
            assert len(notices) == 1 and all(url in notices[0] for url in urls)
        assert {get(url) for url in urls} == {"integrated:1", "integrated:2"}
        if scripts[worker] and scripts[worker][0] == [visit]:
            scripts[worker][0] = [("browser", dict(visit[1], url=urls[0]))]
        accessed.setdefault(worker, []).append(urls)

    rt, root = run_case(tmp_path, scripts, observe)
    assert root.report.verdict == "PASS", root.report.summary
    assert not any(scripts.values())
    assert accessed["n001-root"][0] == accessed["n001-root"][1] == accessed["n003-reviewer"][0]
    assert len(rt.log.query(type="preview_started")) == 2
    views = [row for row in rt.log.iter_events("tools") if row.get("tool") == "browser"
             and row["type"] == "tool_result"]
    assert len(views) == 2 and all("integrated:" in row["result"] for row in views), views
    for url in accessed["n001-root"][0]:
        with pytest.raises(OSError):
            get(url)
    assert len(rt.log.query(type="preview_stopped")) == 2


def test_worker_exit_does_not_kill_the_run_service_and_stop_all_releases_it(tmp_path):
    # The worker's shell is deliberately gone when the parent handles the response.
    samples = []
    partial = ("report", {"verdict": "FAIL", "summary": "Only an infrastructure probe."})
    scripts = {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Prepare preview", "acceptance_cases": ["page"]}],
                           "wait": True})], [partial]],
        "n002-work": [
            [("bash", {"command": COMMAND, "preview": {"name": "one"}})], [partial]],
    }

    def observe(runtime, messages):
        events = runtime.log.query(type="preview_started")
        if events and "n001-root" in messages[0]["content"] and runtime.workers["n002-work"].status == "failed":
            url = events[0]["url"]
            samples.append(get(url))
            runtime.stop_all()
            with pytest.raises(OSError):
                get(url)
            samples.append("closed")

    rt, _ = run_case(tmp_path, scripts, observe, seed={"app.txt": "worker", "serve.py": SERVER})
    assert samples == ["worker:1", "closed"]
    assert len(rt.log.query(type="preview_stopped")) == 1


def test_preview_rejects_invalid_binding_and_cleans_failed_start(tmp_path):
    partial = ("report", {"verdict": "FAIL", "summary": "Exercise setup failures."})
    scripts = {
        "n001-root": [
            [("dispatch", {"children": [{"task": "Prepare", "acceptance_cases": ["page"]}], "wait": True})],
            [partial]],
        "n002-work": [
            [("bash", {"command": [*COMMAND, "--host", "0.0.0.0"], "preview": PREVIEW})],
            [("bash", {"command": COMMAND, "preview": {**PREVIEW, "health": "/missing"},
                       "timeout_seconds": 1.5})],
            [partial]],
    }
    rt, _ = run_case(tmp_path, scripts, lambda *_: None, seed={"app.txt": "worker", "serve.py": SERVER})
    attempts = [e["result"] for e in rt.log.query(type="tool_result") if e["tool"] == "bash"]
    assert len(attempts) == 2 and "127" in attempts[0] and "健康检查" in attempts[1], attempts
    assert not rt.log.query(type="preview_started")
    assert len(rt.log.query(type="preview_stopped")) == 2
    for row in rt.log.query(type="preview_stopped"):
        with pytest.raises(OSError):
            get(f"http://127.0.0.1:{row['port']}/")


@pytest.mark.parametrize("in_subdirectory", [True, False])
def test_preview_follows_a_changed_entry_within_its_checkout(tmp_path, in_subdirectory):
    from forchat.isolation import isolation_scope, workspace_scope
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.page_layout import _check_url
    from forchat.tools.run_command import run_command

    root = tmp_path / "project"
    folder = root / "site" if in_subdirectory else root
    folder.mkdir(parents=True)
    (folder / "app.txt").write_text("live")
    source = folder / "serve.py"
    source.write_text(SERVER)
    log = EventLog(tmp_path / "events")
    host = RunPreviews(log)
    worker = WorkerInstance("owner","work","test")

    def launch():
        raw = run_command(COMMAND, preview={"name":"desk"}, cwd=folder.relative_to(root).as_posix())
        assert raw.startswith("{"), raw
        return json.loads(raw)["urls"][0]

    try:
        with host.scope(worker,lambda: False), workspace_scope(root), isolation_scope(LocalDevelopment()):
            first = launch()
            assert _check_url(first) is None and get(first) == "live:1"
            source.write_text(SERVER.replace('Path("app.txt").read_text()', "'new'"))
            assert _check_url(first)
            second = launch()
            assert second != first
            assert _check_url(second) is None and get(second) == "new:1"
            with pytest.raises(OSError):
                get(first)
    finally:
        host.close()
        log.close()


@pytest.mark.parametrize("command,expected", [
    ("git restore -- package.json package-lock.json; if($LASTEXITCODE){throw 'bad'}; npm.cmd ci --no-audit --no-fund", "."),
    (["pnpm", "--dir", "app", "install", "--frozen-lockfile"], "app"),
    ("& npm.cmd --prefix app ci", "app"),
    ("npm ci --prefix app", "app"),
    ("npm ci --dry-run", ""),
    ("npm --prefix ../other ci", ""),
    ("npm install -g pkg", ""),
    ("git commit -m 'fix; npm ci'", ""),
    ("Write-Output 'npm.cmd ci'", ""),
])
def test_setup_resolution_keeps_the_real_command_and_checkout(command, expected, tmp_path):
    from forchat.node_check_entries import install_directories

    assert list(install_directories(tmp_path, tmp_path, command)) == ([tmp_path/expected] if expected else [])


@pytest.mark.parametrize("compound", [False, True])
@pytest.mark.skipif(not shutil.which("npm"), reason="npm required")
def test_dependency_reinstall_releases_only_the_callers_preview_and_preserves_data(tmp_path, compound):
    import os

    from forchat.isolation import isolation_scope, workspace_scope
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.run_command import run_command

    (tmp_path / "serve.py").write_text(SERVER.replace(
        'Path("app.txt").read_text()', 'str(Path(sys.argv[2]))'))
    (tmp_path / "package.json").write_text('{"name":"probe","version":"1.0.0"}')
    (tmp_path / "package-lock.json").write_text('{"name":"probe","lockfileVersion":3,"packages":{"":{}}}')
    log = EventLog(tmp_path / "events")
    host = RunPreviews(log)
    try:
        with host.scope(WorkerInstance("w","work","test"), lambda:False), workspace_scope(tmp_path), \
                isolation_scope(LocalDevelopment()):
            def launch():
                reply = run_command(COMMAND, preview={"name":"desk"}, timeout_seconds=6)
                assert reply.startswith("{"), reply
                return json.loads(reply)["urls"][0]

            url = launch()
            before = get(url)
            run_command(["npm", "--version"])
            run_command(["node", "-e", "console.log('npm.cmd ci --no-audit')"])
            assert get(url) == before
            command = ["npm", "ci", "--no-audit", "--no-fund"]
            if compound:
                command = ("node --version; npm.cmd ci --no-audit --no-fund; if ($LASTEXITCODE) {throw 'ci failed'}"
                           if os.name == "nt" else "node --version && npm ci --no-audit --no-fund")
            assert "exit=0" in run_command(command)
            assert not host.active(tmp_path)
            with pytest.raises(OSError):
                get(url)
            after = get(launch())
            assert before == after
    finally:
        host.close()
        log.close()


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_managed_preview_accepts_simple_command_text_and_vite_receives_its_assigned_port(tmp_path):
    from forchat.isolation import isolation_scope, workspace_scope
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.run_command import run_command

    vite = tmp_path / "node_modules/vite/bin/vite.js"
    vite.parent.mkdir(parents=True)
    vite.write_text("""
const argv=process.argv.slice(2)
const arg=k=>argv[argv.indexOf(k)+1]
if(arg('--host')!=='127.0.0.1' || !argv.includes('--strictPort')) process.exit(1)
require('http').createServer((req,res)=>res.end(arg('--config'))).listen(+arg('--port'),arg('--host'))
""")
    log = EventLog(tmp_path / "events")
    host = RunPreviews(log)
    cmd = 'node node_modules/vite/bin/vite.js --config "demo preview.mts"'
    try:
        with host.scope(WorkerInstance("w","work","test"), lambda:False), workspace_scope(tmp_path), \
                isolation_scope(LocalDevelopment()):
            for extra in ("; echo later", " && echo later", " --host 0.0.0.0", " --port 8080"):
                assert run_command(cmd + extra, preview={"name": "dev"}).startswith("错误")
            reply = run_command(cmd, preview={"name": "dev"}, timeout_seconds=5)
            assert reply.startswith("{"), reply
            url = json.loads(reply)["urls"][0]
            assert get(url) == "demo preview.mts"
            assert json.loads(run_command(cmd, preview={"name": "dev"}))["urls"] == [url]
    finally:
        host.close()
        log.close()
    with pytest.raises(OSError):
        get(url)


@pytest.mark.skipif(not shutil.which("node"),reason="needs Node")
def test_clean_exit_from_one_shot_script_is_not_a_healthy_preview(tmp_path):
    from forchat.isolation import isolation_scope, workspace_scope
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.run_command import run_command

    (tmp_path/"single.mjs").write_text("console.log('ready')",encoding="utf8")
    log=EventLog(tmp_path/"events")
    host=RunPreviews(log)
    try:
        with host.scope(WorkerInstance("w","work","preview"),lambda:False), workspace_scope(tmp_path), isolation_scope(LocalDevelopment()):
            result=run_command(["node","single.mjs","--port","{port}"],preview={"name":"single"},timeout_seconds=4)
        assert "退出码 0" in result and "持续监听" in result and not host.active(tmp_path)
    finally:
        host.close()
        log.close()


def test_managed_node_script_can_use_automatic_port_zero(tmp_path):
    import socket

    if not shutil.which("node"):
        pytest.skip("Node is unavailable")
    from forchat.isolation import isolation_scope, workspace_scope
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.page_layout import _check_url
    from forchat.tools.run_command import run_command

    app = tmp_path/"server.js"
    app.write_text("""
const server = require('node:http').createServer((req, res) => res.end(String(server.address().port)));
server.listen(Number(process.argv[3]), process.env.HOST);
""", encoding="utf8")
    log = EventLog(tmp_path / "events")
    host = RunPreviews(log)
    try:
        with host.scope(WorkerInstance("w", "work", "preview"), lambda:False), \
                workspace_scope(tmp_path), isolation_scope(LocalDevelopment()):
            out = run_command(["node", "server.js", "--port", "0"], timeout_seconds=3, preview={"name":"ui"})
            assert out.startswith("{"), out
            url = json.loads(out)["urls"][0]
            port = int(get(url))
            assert port > 0 and url == f"http://127.0.0.1:{port}/"
            assert _check_url(url+"items") is None
            with socket.socket() as other:
                other.bind(("127.0.0.1",0))
                assert _check_url(f"http://127.0.0.1:{other.getsockname()[1]}/")
    finally:
        host.close()
        log.close()


@pytest.mark.parametrize("runner", ["npm","pnpm"])
def test_managed_preview_accepts_forwarded_npm_port_and_checks_the_listener(tmp_path, runner):
    from forchat.isolation import command_scope, isolation_scope, workspace_scope
    from forchat.preview_spec import PreviewSpec
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.run_command import run_command

    if not shutil.which("node") or not shutil.which(runner):
        pytest.skip("requires local Node and " + runner)
    command = [runner, "run", "preview", "--", "--port", "{port}"]
    spec = {"name":"ui-preview", "health":"/", "instances":1}
    assert PreviewSpec.parse(spec, command).name == "ui-preview"
    with pytest.raises(ValueError, match="回环"):
        PreviewSpec.parse(spec, [*command,"--host=0.0.0.0"])
    (tmp_path / "package.json").write_text(json.dumps({"name":"ui", "scripts":{"preview":"node preview.cjs"}}))
    (tmp_path / "preview.cjs").write_text("""
const http = require('node:http');
const args = process.argv.slice(2);
if (args[0] !== '--port' || args[1] !== process.env.PORT) process.exit(2);
http.createServer((req,res)=>res.end(args[1])).listen(Number(args[1]),'127.0.0.1');
""", encoding="utf8")
    log = EventLog(tmp_path / "events")
    host = RunPreviews(log)
    try:
        with (host.scope(WorkerInstance("a","work","preview"), lambda:False), workspace_scope(tmp_path),
              isolation_scope(LocalDevelopment()), command_scope("bash")):
            result = run_command(command, preview=spec, timeout_seconds=15)
            assert result.startswith("{"), result
            url = json.loads(result)["urls"][0]
            assert url == f"http://127.0.0.1:{int(get(url))}/"
    finally:
        host.close()
        log.close()


@pytest.mark.skipif(not (shutil.which("node") and shutil.which("npm")), reason="requires local Node")
def test_npm_fixed_loopback_preview_uses_verified_child_port_and_keeps_worktree_boundary(tmp_path):
    from forchat.isolation import isolation_scope, workspace_scope
    from forchat.preview_process import preview_port
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.run_command import run_command

    port = preview_port()
    pkg = {"name": "test", "scripts": {"preview": "node fixed.cjs"}}
    (tmp_path / "package.json").write_text(json.dumps(pkg), encoding="utf8")
    (tmp_path / "fixed.cjs").write_text(f"""
const http = require('node:http')
const s = http.createServer((req, res) => res.end('owned:' + process.env.PORT))
s.listen({port},'127.0.0.1', () => console.log('  ➜  Local:   http://127.0.0.1:{port}/'))
""", encoding="utf8")
    command = ["npm", "run", "preview"]
    log = EventLog(tmp_path/"events")
    host = RunPreviews(log)
    try:
        with host.scope(WorkerInstance("a","work","preview"),lambda:False),workspace_scope(tmp_path),isolation_scope(LocalDevelopment()):
            result = run_command(command,preview={"name":"client"},timeout_seconds=7)
            assert result.startswith("{"),result
            url = json.loads(result)["urls"][0]
            assert url == f"http://127.0.0.1:{port}/"
            assert get(url).startswith("owned:")
            assert host.authorizes(tmp_path,port) is True
            assert host.authorizes(tmp_path/"other",port) is False
            assert host.active(tmp_path)["client"] == [url]
            assert json.loads(run_command(command,preview={"name":"client"}))["urls"] == [url]
            assert len(log.query(type="preview_started")) == 1
    finally:
        host.close()
        log.close()
    with pytest.raises(OSError):
        get(url)


def test_preview_log_cannot_authorize_another_process_server(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from forchat.isolation import isolation_scope, workspace_scope
    from forchat.primitives import EventLog, WorkerInstance
    from forchat.run_previews import RunPreviews
    from forchat.tools.run_command import run_command

    probes = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            probes.append(self.path)
            self.send_response(200)
            self.end_headers()
    foreign = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = foreign.server_port
    thread = Thread(target=foreign.serve_forever, daemon=True)
    thread.start()
    (tmp_path/"fake.py").write_text(
        f"import time\nprint('Local: http://127.0.0.1:{port}/',flush=True)\ntime.sleep(20)",encoding="utf8")
    log = EventLog(tmp_path/"events")
    host = RunPreviews(log)
    try:
        with host.scope(WorkerInstance("a","work","preview"),lambda:False),workspace_scope(tmp_path),isolation_scope(LocalDevelopment()):
            result = run_command(["python","fake.py"],preview={"name":"client"},timeout_seconds=1.7)
            assert result.startswith("错误"), result
            assert not probes
            assert not log.query(type="preview_started")
            assert host.authorizes(tmp_path, port) is not True
    finally:
        host.close()
        log.close()
        foreign.shutdown()
        foreign.server_close()
        thread.join(3)
