"""Exercise the preview API with a verified offline project and no desktop privileges."""
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from forchat.input_snapshot import tree_sha256
from forchat.session_store import SessionStore


def test_verified_static_preview_uses_separate_origin_and_excludes_inputs(tmp_path):
    from forchat.project_preview import ProjectPreviews
    path = tmp_path / "project"
    path.mkdir()
    (path / "index.html").write_text('<button onclick="this.textContent=7">sum</button><script src="main.js"></script>')
    (path / "main.js").write_text("document.title='readings'")
    (path / "forchat-input").mkdir()
    (path / "forchat-input/test.html").write_text("private")
    (path / "secrets.txt").write_text("private")
    snapshot = tree_sha256(path)
    services = SessionStore(tmp_path / ".sessions")
    pid = services.create_project("Preview")["id"]
    rid = "project-maintenance-1122334455667788"
    version={"run_id":rid, "accepted_sha256":snapshot, "artifacts":[], "number":1,
             "summary":"verified", "checks":[], "base_run_id":None, "accepted_at":1}
    class Tasks:
        def versions(self,_pid):
            return [version]
        def _directory(self,_pid):
            return tmp_path
        def accepted_version(self,_pid,run):
            assert run==rid and tree_sha256(path)==snapshot
            return path, version
    from unittest.mock import patch
    with patch("forchat.project_preview.frozen_version_source", return_value=path):
        previews=ProjectPreviews(services,Tasks())
        try:
            assert previews.inventory(pid)["versions"][0]["canPreview"]
            opened=previews.change(pid,rid,"start")["versions"][0]["preview"]
            assert opened["status"]=="ready" and opened["url"].startswith("http://127.0.0.1:")
            url=opened["url"]
            with urlopen(url,timeout=3) as response:
                assert "sandbox allow-scripts" in response.headers["Content-Security-Policy"]
                assert b"<button" in response.read()
            with urlopen(url+"main.js",timeout=3) as response:
                assert response.read()==(path/"main.js").read_bytes()
            for location in ("secrets.txt","forchat-input/test.html","../index.html","%2e%2e/main.js","%5cmain.js"):
                with pytest.raises(HTTPError) as blocked:
                    urlopen(url+location,timeout=4)
                assert blocked.value.code==404
            stopped=previews.change(pid,rid,"stop")["versions"][0]["preview"]
            assert stopped["status"]=="stopped" and not stopped.get("url")
        finally:
            previews.close()
