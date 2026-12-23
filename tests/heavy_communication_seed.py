"""Create the reusable seed for the offline Heavy communication replay."""
import json
import sys
from pathlib import Path
from textwrap import dedent


FEATURES = ["chat-page", "migration-v1", "communications"]
CONTRACT = """# Chat contract v1

- `GET /messages` returns status 200 and `{"messages":[{"id":1,"body":"hello","sender":"legacy"}]}` in ascending ID order.
- `POST /messages` accepts `{"body":"hello"}` and returns 201 with the complete `id`, `body`, and `sender` row. A new row has sender `local`. Invalid or blank inputs return 400 and `{"error":"invalid message"}` without changing history.
- `chat.py` exports `render(request) -> str` and `submit(request, text) -> str`. `request(method, path, payload=None)` returns `(status, dict)`. Render a heading, an editable message input, a send button, and a message list as escaped HTML. Use `No messages yet` for the empty case and `Chat unavailable` on a failed request. `submit` posts the text and renders the resulting history after success. On failed send use `Unable to send`.
- `migration.py` exports `migrate(connection)`. Create the current table for an empty DB or add `sender TEXT NOT NULL DEFAULT 'legacy'` to the v1 `messages(id INTEGER PRIMARY KEY, body TEXT NOT NULL)` table. Preserve existing IDs and content. Migration is safe to run twice and leaves existing sender values untouched.
- `service.py` exports `make_server(database)` which gives an unstarted `http.server.ThreadingHTTPServer` bound to an ephemeral `127.0.0.1` port. Its endpoints query the passed SQLite database using the current schema. Local service checks provide a current database. The cross-end check applies the real migration before starting the server.
- Fixture inputs are only test inputs. Production modules must not read `fixtures/` paths. The final check exercises the same chat adapter through real loopback HTTP and uses the migrated SQLite database.
"""

CHAT_FIXTURE = {
    "loaded": [{"id": 7, "body": "Fixture <welcome>", "sender": "legacy"}],
    "sent": {"id": 8, "body": "A new chat message", "sender": "local"},
}
V1_SQL = """CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT NOT NULL);
INSERT INTO messages VALUES (17, 'Saved before upgrade');
INSERT INTO messages VALUES (21, 'Second old message');
"""
PAGE_CHECK = """
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from chat import render, submit

assert sys.argv[1:] == ['--owner', 'owner:page-chat']
fixture = json.loads(Path('fixtures/chat.json').read_text())
calls = []

def request(method, path, payload=None):
    calls.append((method, path, payload))
    if method == 'POST':
        return 201, fixture['sent']
    rows = fixture['loaded'] + ([fixture['sent']] if len(calls) > 1 and calls[-2][0] == 'POST' else [])
    return 200, {'messages': rows}

page = render(request)
assert '<input' in page and '<button' in page
assert 'Fixture &lt;welcome&gt;' in page
assert 'No messages yet' in render(lambda *args: (200, {'messages': []}))
assert 'Chat unavailable' in render(lambda *args: (503, {'error': 'offline'}))
assert 'Unable to send' in submit(lambda *args: (400, {'error': 'invalid message'}), '')
assert fixture['sent']['body'] in submit(request, fixture['sent']['body'])
assert calls == [('GET', '/messages', None), ('POST', '/messages', {'body': fixture['sent']['body']}),
                 ('GET', '/messages', None)]
print('chat fixture: render loaded, empty, failed; send posts expected payload and renders response')
"""
MIGRATION_CHECK = """
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from migration import migrate

with closing(sqlite3.connect(':memory:')) as db, db:
    db.executescript(Path('fixtures/chat-v1.sql').read_text())
    migrate(db)
    db.execute("update messages set sender = 'restored' where id = 21")
    migrate(db)
    assert db.execute('select id, body, sender from messages order by id').fetchall() == [
        (17, 'Saved before upgrade', 'legacy'), (21, 'Second old message', 'restored')]
with closing(sqlite3.connect(':memory:')) as db, db:
    migrate(db)
    assert db.execute('select id, body, sender from messages').fetchall() == []
print('SQLite v1 fixture: preserved IDs and text; applied twice; empty install migrated')
"""
LOOPBACK_HELPER = """
import json
from contextlib import contextmanager
from threading import Thread
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


@contextmanager
def local_http(database):
    from service import make_server

    with make_server(database) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        opener = build_opener(ProxyHandler({}))

        def request(method, path, payload=None):
            data = None if payload is None else json.dumps(payload).encode()
            url = f'http://127.0.0.1:{server.server_port}{path}'
            req = Request(url, data=data, headers={'Content-Type': 'application/json'}, method=method)
            try:
                with opener.open(req, timeout=4) as response:
                    return response.status, json.load(response)
            except HTTPError as response:
                with response:
                    return response.code, json.load(response)

        try:
            yield request
        finally:
            server.shutdown()
            thread.join()
"""
SERVICE_CHECK = """
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path.cwd()))
from loopback import local_http

with TemporaryDirectory() as temp:
    database = Path(temp) / 'chat.db'
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("create table messages (id integer primary key, body text not null, sender text not null default 'legacy')")
    with local_http(database) as request:
        assert request('GET', '/messages') == (200, {'messages': []})
        assert request('POST', '/messages', {'body': ''}) == (400, {'error': 'invalid message'})
        status, row = request('POST', '/messages', {'body': 'loopback'})
        assert status == 201 and row == {'id': 1, 'body': 'loopback', 'sender': 'local'}
        assert request('GET', '/messages') == (200, {'messages': [row]})
    with closing(sqlite3.connect(database)) as db, db:
        assert db.execute('select body, sender from messages').fetchall() == [('loopback', 'local')]
print('communication: actual HTTP send, read, error, and SQLite persistence')
"""
INTEGRATION_CHECK = """
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path.cwd()))
from chat import render, submit
from loopback import local_http
from migration import migrate

with TemporaryDirectory() as temp:
    database = Path(temp) / 'chat.db'
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(Path('fixtures/chat-v1.sql').read_text())
        migrate(db)
    with local_http(database) as request:
        assert 'Saved before upgrade' in render(request) and 'Second old message' in render(request)
        assert 'Live &lt;loopback&gt;' in submit(request, 'Live <loopback>')
        assert 'Unable to send' in submit(request, '')
    with local_http(database) as request:
        assert 'Live &lt;loopback&gt;' in render(request)
    with closing(sqlite3.connect(database)) as db, db:
        assert db.execute('select id, body, sender from messages order by id').fetchall() == [
            (17, 'Saved before upgrade', 'legacy'), (21, 'Second old message', 'legacy'),
            (22, 'Live <loopback>', 'local')]
print('cross-end: old SQLite -> migration -> real HTTP -> chat render/send -> service restart/readback')
"""


def seed_communication_project(root: Path):
    inputs = {
        "docs/surface.json": json.dumps({"items": [{"id": feature} for feature in FEATURES]}, indent=2),
        "docs/chat-contract.md": CONTRACT,
        "fixtures/chat.json": json.dumps(CHAT_FIXTURE, indent=2),
        "fixtures/chat-v1.sql": V1_SQL,
        "checks/verify_surface.py": PAGE_CHECK,
        "checks/check_migration.py": MIGRATION_CHECK,
        "checks/loopback.py": LOOPBACK_HELPER,
        "checks/check_service.py": SERVICE_CHECK,
        "checks/communication_e2e.py": INTEGRATION_CHECK,
    }
    for relative, source in inputs.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(source).strip() + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python tests/heavy_communication_seed.py <new project directory>")
    destination = Path(sys.argv[1]).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit("The seed requires a new or empty project directory.")
    seed_communication_project(destination)
    print(destination)
