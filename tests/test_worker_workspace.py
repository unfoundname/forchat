"""Worker checkout, terminal, listener and Git records must use the same server-side handle."""
import os
from pathlib import Path

import pytest
from test_desktop_authority import service
from test_requirement_driven import _scenario, _write_and_commit
from test_worker_terminal import channel, eventually, running_project, send

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")


@pytest.fixture
def siblings(tmp_path, monkeypatch):
    scripts = _scenario(False)
    for worker, name in (("n003-work", "alpha"), ("n004-work", "beta")):
        scripts[worker][:0] = [
            [("rename", {"name": name}), *_write_and_commit(name, {"index.html": "<p>" + name + "</p>\n"})],
            [("bash", {"command": "Write-Output '" + name + " ready'; "
                       "Start-Process -FilePath python.exe -WindowStyle Hidden "
                       "-ArgumentList '-m','http.server','0','--bind','127.0.0.1'; Start-Sleep -Seconds 75"})],
        ]
    for request, console, run_id, _ in running_project(tmp_path, monkeypatch, scripts):
        prefix = console.removesuffix("console")

        def state():
            proj = next(p for p in request("/workspace")["projects"] if p["name"] == "读数")
            return [s for s in proj.get("workerSpaces", ()) if s["worker"] in ("n003-work", "n004-work")
                    and s["terminal"] and s["canTakeOver"]]

        spaces = eventually(state, lambda rows: len(rows) == 2, timeout=50)
        yield request, prefix, run_id, sorted(spaces, key=lambda s: s["worker"])


def test_same_path_five_surfaces_and_exclusive_write_lease(siblings):
    api, prefix, run_id, (left, right) = siblings
    paths, pids, ports, heads = [], set(), set(), []
    for space, name in ((left, "alpha"), (right, "beta")):
        desk = prefix + space["id"] + "/"
        assert space["terminal"] == space["id"] and space["run"] == run_id
        assert space["kind"] == "worktree" and not space["canWrite"]
        preview = eventually(lambda: api(desk + "preview"), lambda state: state.get("urls"), timeout=35)
        services = api(desk + "services")["serviceStatus"]["services"]
        assert len(services) == 1 and services[0]["space"] == space["id"]
        port = services[0]["members"][0]["ports"][0]["port"]
        assert preview["urls"] == [f"http://127.0.0.1:{port}/"]
        ports.add(port)
        shell = api(desk + "console")
        assert [r["id"] for r in shell["channels"]] == [space["id"]]
        row = shell["channels"][0]
        pids.add(row["pid"])
        assert name + " ready" in "".join(s["text"] for s in shell["lines"])
        path = Path(api(desk + "source")["source"])
        assert path == Path(row["cwd"]) and path.name == space["directory"]
        paths.append(path)
        assert name in api(desk + "document?path=index.html")["text"]
        assert "index.html" in str(api(desk + "repository"))
        state = api(desk + "git")
        assert [r["name"] for r in state["branches"]] == [state["branch"]]
        heads.append(state["head"])
        history = api(desk + "git-history")
        assert history["defaultRef"] == state["branch"] and name in str(history["commits"][0])
        api(desk + "git-history?allBranches=1", expect=400)
        api(desk + "document?path=../outside.txt", expect=400)
        api(desk + "services", {"action": "stop", "ids": [services[0]["id"]]}, expect=409)
    assert len(ports) == len(pids) == 2 and paths[0] != paths[1] and heads[0] != heads[1]

    a, b = (prefix + s["id"] + "/" for s in (left, right))
    api(a + "git-history?commit=" + heads[1], expect=400)
    api(a + "console?selected=" + right["id"], expect=409)
    api(a + "console", {"action": "takeOver", "id": right["id"], "generation": right["generation"]}, expect=409)
    api(prefix + "absent/document?path=index.html", expect=404)
    doc = api(a + "document?path=index.html")
    change = {"action": "save", "path": "index.html", "text": "only alpha", "revision": doc["revision"]}
    api(a + "document", dict(change, generation=left["generation"]), expect=409)
    row, _ = channel(api, a + "console", left["id"])
    wait = send(api, a + "console", row, "takeOver")
    send(api, a + "console", wait, "interrupt")
    held, _ = eventually(lambda: channel(api, a + "console", left["id"]), lambda x: x[0]["control"] == "operator")
    lease = {"generation": held["generation"]}
    api(a + "document", dict(change, generation=left["generation"]), expect=409)
    api(b + "document", {**change, **lease}, expect=409)
    api(a + "document", {**change, **lease})
    assert (paths[0] / "index.html").read_text(encoding="utf8") == "only alpha"
    assert "beta" in (paths[1] / "index.html").read_text(encoding="utf8")
    version = api(a + "git")["version"]
    api(a + "git", {**lease, "action": "branch", "version": version, "branch": "escape"}, expect=409)
    staged = api(a + "git", {**lease, "action": "stage", "version": version, "paths": ["index.html"]})
    assert staged["changes"][0]["index"] and not api(b + "git")["changes"]
    send(api, a + "console", held, "release")
    api(a + "document", {"action": "create", "path": "unwanted.txt", **lease}, expect=409)
    assert not (paths[0] / "unwanted.txt").exists()


def test_reopen_from_project_run_does_not_run_commands(tmp_path, monkeypatch):
    for api, console, run_id, _ in running_project(tmp_path, monkeypatch, _scenario(False)):
        prefix = console.removesuffix("console")
        result = eventually(lambda: api("/runs/" + run_id), lambda r: not r["alive"], timeout=110, interval=1)
        assert result["status"] == "done"
    headers = {"X-ForChat-Workspace-Token": os.environ["FORCHAT_WORKSPACE_TOKEN"]}
    with service(tmp_path / "data") as (api, _):
        load = prefix + "spaces?runId=" + run_id
        api(load, expect=403)
        assert api(load, headers=headers)["restored"]
        assert not api(load, headers=headers)["restored"]
        project = next(p for p in api("/workspace", headers=headers)["projects"] if p["name"] == "读数")
        spaces = project["workerSpaces"]
        assert all(s["archived"] and not s["canWrite"] and not s["terminal"] for s in spaces)
        parent = next(w for w in spaces if w["worker"] == "n002-work")
        desk = prefix + parent["id"] + "/"
        assert api(desk + "preview", headers=headers)["file"] == "index.html"
        assert not api(desk + "console", headers=headers)["channels"]
        api(desk + "document", {"action": "create", "path": "race.txt"}, headers=headers, expect=409)
        root = Path(api(desk + "source", headers=headers)["source"])
        (root / ".git").rename(root / "missing-git-binding")
        api(desk + "document?path=index.html", headers=headers, expect=404)
        api(desk + "preview", headers=headers, expect=404)
