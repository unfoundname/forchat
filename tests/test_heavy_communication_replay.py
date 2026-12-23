"""Deterministic responder, real Heavy worktrees and fixture-to-loopback acceptance."""
import json
import time
from hashlib import sha256
from textwrap import dedent
from threading import Event

from forchat.heavy_check_scope import refresh_scope
from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace
from forchat.project_candidate import freeze_project_candidate
from forchat.project_task_workflow import verification_only
from forchat.providers import FakeProvider, TemplateResponder, tool_chunks
from forchat.tool_bridge import build
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository
from heavy_communication_seed import CONTRACT, FEATURES, seed_communication_project
from test_worker_workflow_contracts import _workflow


CHAT = """
from html import escape


FORM = '<form><input name="message"><button>Send</button></form>'


def render(request):
    status, result = request('GET', '/messages')
    if status != 200:
        return '<h1>Chat unavailable</h1>' + FORM
    items = ''.join('<li>' + escape(row['body']) + '</li>' for row in result['messages'])
    return '<h1>Chat</h1>' + FORM + ('<ul>' + items + '</ul>' if items else '<p>No messages yet</p>')


def submit(request, text):
    status, _ = request('POST', '/messages', {'body': text})
    return render(request) if status == 201 else '<p>Unable to send</p>' + FORM
"""
MIGRATION = """
def migrate(connection):
    connection.execute("create table if not exists messages (id integer primary key, body text not null, sender text not null default 'legacy')")
    columns = {field[1] for field in connection.execute('pragma table_info(messages)')}
    if 'sender' not in columns:
        connection.execute("alter table messages add column sender text not null default 'legacy'")
"""
SERVICE = """
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_server(database):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def rows(self):
            with closing(sqlite3.connect(database)) as db, db:
                db.row_factory = sqlite3.Row
                return [dict(row) for row in db.execute('select id, body, sender from messages order by id')]

        def do_GET(self):
            if self.path == '/messages':
                self.reply(200, {'messages': self.rows()})
            else:
                self.reply(404, {'error': 'unknown route'})

        def do_POST(self):
            if self.path != '/messages':
                self.reply(404, {'error': 'unknown route'})
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
            except ValueError:
                payload = None
            text = payload.get('body') if isinstance(payload, dict) else None
            if not isinstance(text, str) or not text.strip():
                self.reply(400, {'error': 'invalid message'})
                return
            with closing(sqlite3.connect(database)) as db, db:
                new = db.execute('insert into messages (body, sender) values (?, ?)', (text, 'local'))
            self.reply(201, {'id': new.lastrowid, 'body': text, 'sender': 'local'})

    return ThreadingHTTPServer(('127.0.0.1', 0), Handler)
"""


def test_chat_and_migration_ship_before_blocked_communications_then_integrate(tmp_path):
    run = tmp_path / "run"
    workspace = RunWorkspace.at(tmp_path / "project")
    project = workspace.root
    seed_communication_project(project)
    initialize_snapshot_repository(project)
    factory = GitWorktreeFactory(project, project / ".worktrees" / run.name)
    baseline = factory.revision(project)
    definition = verification_only(_workflow("heavy"))

    page_check = {"name": "chat-fixture", "script": "checks/verify_surface.py", "args": ["--owner", "owner:page-chat"]}
    migration_check = {"name": "sqlite-v1", "script": "checks/check_migration.py"}
    transport_check = {"name": "service-loopback", "script": "checks/check_service.py"}
    page_scope = {"checks": [page_check], "candidate_files": ["chat.py"],
                  "baseline_files": ["docs/chat-contract.md", "fixtures/chat.json"]}
    migration_scope = {"checks": [migration_check], "candidate_files": ["migration.py"],
                       "baseline_files": ["docs/chat-contract.md", "fixtures/chat-v1.sql"]}
    transport_scope = {"checks": [transport_check], "candidate_files": ["service.py"],
                       "baseline_files": ["docs/chat-contract.md", "checks/loopback.py"]}
    backend_scope = {"checks": [migration_check, transport_check], "candidate_files": ["migration.py", "service.py"],
                     "baseline_files": ["docs/chat-contract.md", "checks/loopback.py", "fixtures/chat-v1.sql"]}
    integration_scope = {"checks": [{"name": "chat-migration-loopback", "script": "checks/communication_e2e.py"}],
                         "candidate_files": ["chat.py", "migration.py", "service.py"],
                         "baseline_files": ["docs/chat-contract.md", "checks/loopback.py", "fixtures/chat-v1.sql"]}
    page_state = {"name": page_check["name"], "setup": "Load and submit against the frozen local chat fixture",
                  "expected": "Loaded, empty, error and send paths work without a backend",
                  "owners": ["owner:page-chat"]}
    page_results = {page_state["name"]: {"status": "passed", "observation": "Fixture-driven render and send passed."}}
    communications_held = Event()

    def tool(name, **args):
        return tool_chunks([(name, args)])

    def sign(summary, **extra):
        return tool("report", verdict="PASS", summary=summary, **extra)

    def check_report(summary):
        return [tool("run_checks"), sign(summary, include_check_receipt=True)]

    def publish(path, content):
        return [tool("write_file", path=path, content=dedent(content).strip() + "\n"),
                tool("git", args=["add", "--", path]), tool("git", args=["commit", "-m", f"Implement {path}"])]

    def publish_while_communications_waits(path, content):
        write, *commit = publish(path, content)

        def after_communications_started(_messages):
            assert communications_held.wait(30)
            return write

        return [after_communications_started, *commit]

    def input_pin(path):
        return {"path": path, "sha256": sha256((project / path).read_bytes()).hexdigest()}

    def read_task(task):
        def read(_messages):
            worker, = [worker for worker in runtime.workers.values() if worker.task == task]
            return tool("read_worker_report", worker_id=worker.id)
        return read

    def received(messages):
        message = next(message for message in reversed(messages) if message["role"] == "tool")
        report = json.loads(message["content"])
        assert report["verdict"] == "PASS" and report["check_receipt"], report
        return report["source_commit"]

    def merge(messages):
        return tool("git", args=["merge", "--no-edit", received(messages)])

    def hold_service(_messages):
        communications_held.set()
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            workers = tuple(runtime.workers.values())
            local = [worker for worker in workers if worker.task in {"Deliver chat page", "Deliver SQLite migration"}]
            if len(local) == 2 and all(worker.report and worker.report.verdict == "PASS"
                                       and worker.report.check_receipt
                                       and runtime.log.query(type="report", worker_id=worker.id) for worker in local):
                assert not (project / "service.py").exists()
                for worker in local:
                    checkout = project / worker.dispatch_preflight["slice_checkout"]
                    assert not (checkout / "service.py").exists()
                return publish("service.py", SERVICE)[0]
            time.sleep(0.02)
        raise AssertionError("Local deliverables did not sign before the communications worker was released")

    migration = {"template": "project_slice", "task": "Deliver SQLite migration", "dedupe_key": "owner:migration",
                 "check_scope": migration_scope, "required_reads": ["docs/chat-contract.md", "fixtures/chat-v1.sql"],
                 "required_inputs": [input_pin("fixtures/chat-v1.sql")], "required_outputs": ["migration.py"]}
    transport = {"template": "project_slice", "task": "Deliver communications", "dedupe_key": "owner:communication",
                 "check_scope": transport_scope, "required_reads": ["docs/chat-contract.md"],
                 "required_outputs": ["service.py"]}
    script = TemplateResponder({
        "root": [tool("bash", command=["python", "-c", "print('should be unavailable')"]),
                 tool("write_contract", key="chat-api", status="frozen", covers=FEATURES, content=CONTRACT),
                 tool("spawn_batch", children=[
                     {"template": "frontend_part", "task": "Lead frontend", "check_scope": page_scope,
                      "acceptance_cases": [page_state]},
                     {"template": "backend_lead", "task": "Lead backend", "check_scope": backend_scope},
                 ], wait=False), tool("wait_workers"), read_task("Lead frontend"), merge, read_task("Lead backend"), merge,
                 tool("run_checks", **integration_scope),
                 tool("spawn", template="final_verify", task="Verify integrated chat over actual HTTP", wait=True,
                      check_scope=integration_scope), sign("Confirmed the current independent cross-end receipt.")],
        "frontend_part": [tool("spawn", template="ui_page_lead", task="Deliver chat page", wait=True,
                               dedupe_key="owner:page-chat", check_scope=page_scope, acceptance_cases=[page_state],
                               required_reads=["docs/chat-contract.md", "fixtures/chat.json"],
                               required_inputs=[input_pin("fixtures/chat.json")], required_outputs=["chat.py"]),
                          read_task("Deliver chat page"), merge,
                          tool("spawn", template="ui_acceptance", task="Check integrated frontend fixture", wait=True),
                          tool("run_checks"), sign("Chat page checked locally with frozen fixture.",
                                                    include_check_receipt=True, case_results=page_results)],
        "ui_page_lead": [*publish_while_communications_waits("chat.py", CHAT), tool("run_checks"),
                         tool("spawn", template="ui_acceptance", task="Check independent chat page fixture", wait=True),
                         sign("Actual chat page locally verified; communication service untested.",
                              include_check_receipt=True, case_results=page_results)],
        "ui_acceptance": [tool("run_checks"), sign("Read and send against the fixture.",
                                                  include_check_receipt=True, case_results=page_results)] * 2,
        "backend_lead": [tool("spawn_batch", children=[transport, migration], wait=True),
                         read_task("Deliver SQLite migration"), merge, read_task("Deliver communications"), merge,
                         *check_report("Both back-end modules checked against their own inputs.")],
        "final_verify": [tool("spawn", template="code_reviewer", task="Review the actual handoff files", wait=False),
                         tool("run_checks"), tool("wait_workers"),
                         sign("Independent cross-end loopback, migration, restart and error path passed.",
                              include_check_receipt=True)],
        "code_reviewer": [tool("read", path="chat.py"), tool("read", path="migration.py"), tool("read", path="service.py"),
                          tool("run_checks", **integration_scope),
                          tool("verify_contract", key="chat-api"),
                          tool("read_worker_report", worker_id="n001-root"),
                          sign("Reviewed all three merged source files.")],
    })
    part_scripts = {
        "Deliver SQLite migration": iter([*publish_while_communications_waits("migration.py", MIGRATION),
                                          *check_report("v1 migration locally verified.")]),
        "Deliver communications": iter([hold_service, *publish("service.py", SERVICE)[1:],
                                        *check_report("Real server locally verified after the two local deliveries.")]),
    }

    def respond(messages):
        task = next((message["content"] for message in messages
                     if message["role"] == "user" and message["content"] in part_scripts), None)
        action = next(part_scripts[task]) if task else script(messages)
        return action(messages) if callable(action) else action

    runtime = Runtime(definition, FakeProvider(respond), run, workspace=workspace, worktree_factory=factory,
                      external_tools=build(), guard=Policy(project).check, before_finish=freeze_project_candidate,
                      refresh_check_scope=refresh_scope)
    try:
        root = runtime.start("Show chat and migration progress while the real communication service is held back.")
        assert root.report.verdict == "PASS", root.report
        assert not root.report.stage_receipts
        assert "bash" not in definition.workers[definition.entry].tools
        assert not {"run_checks", "verify_contract", "read_worker_report"} & set(definition.workers["code_reviewer"].tools)
        journal = list(runtime.log.iter_events())
        workers = {worker.task: worker for worker in runtime.workers.values()}
        chat, migration_worker, service = (workers[task] for task in
            ("Deliver chat page", "Deliver SQLite migration", "Deliver communications"))
        service_write = next(index for index, event in enumerate(journal)
                             if event["type"] == "tool_call" and event.get("worker_id") == service.id
                             and event.get("tool") == "write_file")
        service_start = next(index for index, event in enumerate(journal)
                             if event["type"] == "worker_started" and event.get("worker_id") == service.id)
        for worker, file, check in ((chat, "chat.py", page_check), (migration_worker, "migration.py", migration_check)):
            checkout = project / worker.dispatch_preflight["slice_checkout"]
            commit = worker.report.source_commit
            assert checkout != project and baseline != commit == factory.revision(checkout)
            receipt = worker.report.check_receipt
            assert receipt["checks"][0]["name"] == check["name"] and receipt["baseline"]
            assert receipt["candidate_files"] == {
                (checkout / file).relative_to(project).as_posix(): sha256((checkout / file).read_bytes()).hexdigest(),
            }
            report_event = next(index for index, event in enumerate(journal)
                                if event["type"] == "report" and event["worker_id"] == worker.id)
            assert service_start < report_event < service_write
        verifier = workers["Verify integrated chat over actual HTTP"]
        code_reviewer = workers["Review the actual handoff files"]
        assert verifier.parent_id == root.id
        assert not any(worker.template == "integrator" for worker in runtime.workers.values())
        frontend, backend = (workers[task] for task in ("Lead frontend", "Lead backend"))
        combined = factory.revision(project)
        assert combined not in {baseline, frontend.report.source_commit, backend.report.source_commit}
        assert set(verifier.report.check_receipt["candidate_files"]) == {"chat.py", "migration.py", "service.py"}
        for worker in (chat, migration_worker, service, frontend, backend):
            assert factory.integrated(worker.report.source_commit)
        integrated_checks = [event for event in journal if event["type"] == "checks_result"
                             and event.get("check_names") == ["chat-migration-loopback"]]
        assert [(event["worker_id"], event["passed"]) for event in integrated_checks] == [
            (root.id, True), (verifier.id, True),
        ]
        assert all(event["scoped"] for event in integrated_checks if event["worker_id"] != root.id)
        assert all(event["ts"] > journal[service_write]["ts"] for event in integrated_checks)
        assert not runtime.log.query(type="spawn_rejected")
        rejected = runtime.log.query(type="tool_rejected")
        assert {(event["worker_id"], event["tool"]) for event in rejected} == {
            (root.id, "bash"), (code_reviewer.id, "run_checks"), (code_reviewer.id, "verify_contract"),
            (code_reviewer.id, "read_worker_report"),
        }
        assert all(event["reason"] == "not_in_whitelist" for event in rejected)
        verified = next(index for index, event in enumerate(journal)
                        if event["type"] == "report" and event["worker_id"] == verifier.id)
        assert [event["tool"] for event in journal[verified:] if event["type"] == "tool_call"
                and event["worker_id"] == root.id] == ["report"]
        assert journal[-1]["type"] == "run_finished" and journal[-1]["status"] == "done"
        assert (run / "workspace/chat.py").is_file()
    finally:
        runtime.log.close()
