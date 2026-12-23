"""Local HTTP fixture for version and persisted state checks."""
import json
import sqlite3
import sys
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

version, db, ready = sys.argv[1:]


class Handler(BaseHTTPRequestHandler):
    def send_json(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.send_json(200, {"status": "ok", "version": version})
            return
        if not self.path.startswith("/items/"):
            self.send_json(404, {})
            return
        with closing(sqlite3.connect(db)) as connection:
            row = connection.execute(
                "SELECT label FROM items WHERE id=?", (self.path.rsplit("/", 1)[1],),
            ).fetchone()
        self.send_json(200, {"label": row[0]}) if row else self.send_json(404, {})

    def do_POST(self):
        if self.path != "/items":
            self.send_json(404, {})
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with closing(sqlite3.connect(db)) as connection, connection:
            cursor = connection.execute("INSERT INTO items(label) VALUES(?)", (body["label"],))
            key = cursor.lastrowid
        self.send_json(201, {"id": key})


with closing(sqlite3.connect(db)) as connection, connection:
    connection.execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, label TEXT NOT NULL)")
with HTTPServer(("127.0.0.1", 0), Handler) as server:
    Path(ready).write_text(str(server.server_port), encoding="utf-8")
    server.serve_forever()
