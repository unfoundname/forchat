"""Project file citations follow the bound project, not paths supplied by replies."""
import os
import shutil
from http.server import ThreadingHTTPServer
from json import load
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from forchat import subproc
from forchat.server import _make_handler
from forchat.session_store import SessionStore
from test_server import _manager


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required for tracked source previews")
def test_project_source_file_is_scoped_to_current_tracked_working_tree(tmp_path):
    root = tmp_path.resolve()
    repo = root / "repo"
    repo.mkdir()

    def git(*arguments):
        result = subproc.run(["git", *arguments], cwd=repo, timeout=20)
        assert result.returncode == 0, result.stderr

    git("init")
    tracked = repo / "src" / "读我 #1.py"
    tracked.parent.mkdir()
    tracked.write_bytes(b"print('old')")
    (repo / "view.html").write_bytes(b"<script>throw new Error('source')</script>")
    (repo / "credentials.json").write_bytes(b'{"secret":"fixture"}')
    (repo / "large.txt").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    (repo / "unknown.rtf").write_bytes(b"unsupported")
    staged = [tracked.relative_to(repo).as_posix(), "view.html", "credentials.json", "large.txt", "unknown.rtf"]
    outside = root / "outside.py"
    outside.write_bytes(b"must not be served")
    linked = repo / "hardlink.py"
    try:
        os.link(outside, linked)
    except OSError:
        pass
    if linked.exists():
        staged.append(linked.name)
    git("add", "-f", "--", *staged)
    tracked.write_bytes(b"print('latest')")
    (repo / "untracked.py").write_bytes(b"untracked")
    (repo / ".gitignore").write_text("private-cache/\n", encoding="utf-8")
    (repo / "private-cache").mkdir()
    (repo / "private-cache" / "entry.txt").write_bytes(b"ignored")
    (repo / "src" / "README.md").write_bytes(b"# Sources\n")

    manager = _manager(root)
    sessions = SessionStore(root / ".sessions")
    project_id = sessions.create_project("已绑定项目")["id"]
    unbound_id = sessions.create_project("未绑定项目")["id"]
    handler = _make_handler(manager)
    manager.project_tasks.bind(project_id, str(repo))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"

    def open_file(path, project=project_id, headers=None):
        url = f"{origin}/projects/{project}/source-file?{urlencode({'path': path})}"
        return urlopen(Request(url, headers=headers or {}), timeout=8)

    try:
        base = f"{origin}/projects/{project_id}"
        with urlopen(base + "/repository") as response:
            entries = load(response)["entries"]
        assert entries[0]["name"] == "src" and entries[0]["kind"] == "directory"
        assert "untracked.py" in {r["name"] for r in entries}
        assert not {"credentials.json", ".git", "private-cache", "hardlink.py"} & {r["name"] for r in entries}
        with urlopen(base + "/repository?path=src") as response:
            assert load(response)["readme"] == "README.md"
        with urlopen(base + "/repository-file?path=src/README.md") as response:
            assert response.read() == b"# Sources\n"
        for url in ("/repository?path=..", "/repository?path=private-cache", "/repository-file?path=private-cache/entry.txt"):
            with pytest.raises(HTTPError) as denied:
                urlopen(base+url)
            assert denied.value.code == 404
        with urlopen(f"{origin}/projects/{project_id}/source", timeout=8) as response:
            assert load(response) == {"source": str(repo)}
        for project, headers, code in (
            (unbound_id, {}, 404),
            ("missing-project", {}, 404),
            (project_id, {"Origin": "https://example.invalid", "Sec-Fetch-Site": "cross-site"}, 403),
        ):
            with pytest.raises(HTTPError) as failure:
                urlopen(Request(f"{origin}/projects/{project}/source", headers=headers), timeout=8)
            assert failure.value.code == code
        for path in (tracked.relative_to(repo).as_posix(), str(tracked)):
            with open_file(path) as response:
                assert response.read() == b"print('latest')"
                assert response.headers.get_content_type() == "text/plain"
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        with open_file("view.html") as response:
            assert response.headers.get_content_type() == "text/plain"
        for path in ("untracked.py", "credentials.json", "unknown.rtf", "../outside.py", str(outside), "src/../view.html"):
            with pytest.raises(HTTPError) as failure:
                open_file(path)
            assert failure.value.code == 404
        if linked.exists():
            with pytest.raises(HTTPError) as failure:
                open_file(linked.name)
            assert failure.value.code == 404
        for path, project, headers, code in (
            ("view.html", unbound_id, {}, 404),
            ("view.html", project_id, {"Origin": "https://example.invalid", "Sec-Fetch-Site": "cross-site"}, 403),
            ("large.txt", project_id, {}, 413),
        ):
            with pytest.raises(HTTPError) as failure:
                open_file(path, project=project, headers=headers)
            assert failure.value.code == code
    finally:
        server.shutdown()
        server.server_close()
        handler.stop_triggers()
        thread.join(timeout=2)
