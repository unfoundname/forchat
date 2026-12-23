"""Project-scoped read-only Git history against local repositories."""
import json
import shutil
from types import SimpleNamespace

import pytest

from forchat import subproc
from forchat.primitives import EventLog
from forchat.project_development_http import _git_history
from forchat.project_git_history import (
    capture_project_git_end,
    capture_project_git_start,
    project_git_history,
)
from forchat.project_tasks import ProjectTasks
from forchat.session_store import SessionStore
from forchat.worktree import initialize_snapshot_repository


def _store(root):
    sessions = SessionStore(root / "sessions")
    manager = SimpleNamespace(runs_root=root / "runs")
    manager.project_tasks = ProjectTasks(manager, sessions)
    return manager, sessions


def _git(repo, *args):
    result = subproc.run(["git", *args], cwd=repo, timeout=15)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required to read local history")
def test_project_history_pages_checkout_and_links_only_explicit_owned_runs(tmp_path):
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "潮笺开发者")
    _git(repo, "config", "user.email", "example@example.invalid")
    _git(repo, "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-m", "初始提交")
    initial = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-c", "feature/chat")
    _git(repo, "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-m", "新增聊天历史")
    head = _git(repo, "rev-parse", "HEAD")
    # A tag with the same short name must not select different history.
    _git(repo, "tag", "feature/chat", initial)
    (repo / "draft.txt").write_text("leave the worktree alone", encoding="utf-8")
    dirty = _git(repo, "status", "--short")

    manager, sessions = _store(tmp_path)
    project = sessions.create_project("潮笺")
    other = sessions.create_project("其他项目")
    manager.project_tasks.bind(project["id"], str(repo))
    discussion = sessions.create("聊天历史", project["id"], project["name"])
    elsewhere = sessions.create("另一个会话", other["id"], other["name"])
    sessions.attach_run(discussion["id"], "project-run")
    sessions.attach_run(elsewhere["id"], "other-run")
    profiles = sessions.root / "project-previews"
    profiles.mkdir()
    (profiles / f"{project['id']}.json").write_text(json.dumps({"versions": [
        {"commit": head, "runId": "project-run"}, {"commit": initial, "runId": "other-run"},
    ]}), encoding="utf-8")

    first = project_git_history(project["id"], manager, sessions, limit=1)
    commit, = first["commits"]
    assert first["available"] and first["hasMore"]
    assert first["defaultRef"] in {row["name"] for row in first["refs"] if row["commit"] == head}
    assert commit["id"] == head and commit["parents"] == [initial]
    assert commit["author"] == "潮笺开发者" and commit["title"] == "新增聊天历史"
    assert commit["runIds"] == ["project-run"] and type(commit["createdAt"]) is int
    assert "example@example.invalid" not in json.dumps(first)
    assert str(repo) not in json.dumps(first)
    def commit_detail(sha):
        return _git_history(SimpleNamespace(path=f"/projects/{project['id']}/git-history?commit={sha}"),
                            manager, sessions, project["id"])["commit"]
    assert commit_detail(head) == commit

    older = project_git_history(project["id"], manager, sessions, limit=1, offset=1)
    record, = older["commits"]
    assert record["id"] == initial and record["parents"] == [] and record["runIds"] == []
    assert commit_detail(initial) == record
    assert not older["hasMore"]
    branch = project_git_history(project["id"], manager, sessions, ref="main")
    assert [row["id"] for row in branch["commits"]] == [initial]
    assert project_git_history(project["id"], manager, sessions, ref="main", run_id="project-run")["commits"] == []
    with pytest.raises(ValueError, match="不属于"):
        project_git_history(project["id"], manager, sessions, run_id="other-run")
    with pytest.raises(ValueError, match="ID"):
        project_git_history(project["id"], manager, sessions, run_id="../other-run")
    with pytest.raises(ValueError, match="本地 Git 分支"):
        project_git_history(project["id"], manager, sessions, ref="main~1")
    with pytest.raises(ValueError, match="Git 历史分页"):
        project_git_history(project["id"], manager, sessions, limit=-1)
    assert _git(repo, "status", "--short") == dirty

    _git(repo, "switch", "--detach", initial)
    detached = project_git_history(project["id"], manager, sessions)
    assert detached["defaultRef"] is None
    assert [row["id"] for row in detached["commits"]] == [initial]
    # The registered commit is on feature/chat, even though the current checkout is older.
    scoped = project_git_history(project["id"], manager, sessions, run_id="project-run", limit=1)
    assert [row["id"] for row in scoped["commits"]] == [head] and not scoped["hasMore"]
    assert project_git_history(project["id"], manager, sessions, run_id="project-run", offset=1)["commits"] == []


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required to read local history")
def test_owned_private_run_repository_omits_seed_and_pages_real_work(tmp_path, monkeypatch):
    manager, sessions = _store(tmp_path)
    project = sessions.create_project("项目")
    discussion = sessions.create("讨论", project["id"], project["name"])
    run_id = "project-maintenance-abcdef123456"
    sessions.attach_run(discussion["id"], run_id)
    run = manager.runs_root / run_id
    workspace = run / "workspace"
    workspace.mkdir(parents=True)
    initialize_snapshot_repository(workspace)

    def history(**options):
        return project_git_history(project["id"], manager, sessions, run_id=run_id, **options)

    assert history()["commits"] == []  # no host record binds this private repository yet
    log = EventLog(run)
    log.append("run_resource_limits", seeded_worktrees=True)
    log.close()
    assert history()["available"] and not history()["commits"]
    # A worker can commit in the same second as its parent branch.
    with monkeypatch.context() as dates:
        dates.setenv("GIT_AUTHOR_DATE", "2026-12-01T12:00:00+00:00")
        dates.setenv("GIT_COMMITTER_DATE", "2026-12-01T12:00:00+00:00")
        _git(workspace, "commit", "--allow-empty", "-m", "完成第一项")
        first = _git(workspace, "rev-parse", "HEAD")
        _git(workspace, "switch", "-c", "worker")
        _git(workspace, "commit", "--allow-empty", "-m", "完成第二项")
        second = _git(workspace, "rev-parse", "HEAD")
    _git(workspace, "switch", "integration")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "unrelated"))
    page = history(limit=1)
    record, = page["commits"]
    assert record["id"] == second and record["runIds"] == [run_id] and page["hasMore"]
    older = history(limit=1, offset=1)
    assert [row["id"] for row in older["commits"]] == [first] and not older["hasMore"]
    assert [row["id"] for row in history(ref="integration")["commits"]] == [first]
    url = f"/projects/{project['id']}/git-history?runId={run_id}&limit=1&offset=1"
    assert _git_history(SimpleNamespace(path=url), manager, sessions, project["id"]) == older
    with pytest.raises(ValueError, match="查询参数"):
        _git_history(SimpleNamespace(path=url + "&runId=other"), manager, sessions, project["id"])


def test_batch_run_lookup_uses_recorded_project_membership(tmp_path):
    manager, sessions = _store(tmp_path)
    project = sessions.create_project("批次项目")
    other = sessions.create_project("其他项目")
    batch_id, run_id = "0123456789ab", "batch-0123456789ab-0123456789ac"
    directory = manager.runs_root / ".batches" / batch_id
    directory.mkdir(parents=True)
    (directory / "batch.json").write_text(json.dumps({
        "projects": [{"id": project["id"], "attempts": [{"run_id": run_id}]}]
    }), encoding="utf-8")
    assert project_git_history(project["id"], manager, sessions, run_id=run_id)["commits"] == []
    with pytest.raises(ValueError, match="不属于"):
        project_git_history(other["id"], manager, sessions, run_id=run_id)


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required to freeze commit history")
def test_bound_run_history_keeps_only_its_range_after_project_changes(tmp_path):
    manager, sessions = _store(tmp_path)
    project = sessions.create_project("直接开发")
    session = sessions.create("开发", project["id"], project["name"])
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Developer")
    _git(repo, "config", "user.email", "dev@example.invalid")
    _git(repo, "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-m", "existing")
    original = _git(repo, "rev-parse", "HEAD")
    manager.project_tasks.bind(project["id"], str(repo))
    run_id = "project-maintenance-0123456789abcdef"
    run = manager.runs_root / run_id
    run.mkdir(parents=True)
    sessions.attach_run(session["id"], run_id)
    capture_project_git_start(run, repo)
    _git(repo, "switch", "-c", "editor")
    _git(repo, "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-m", "deliver editor")
    editor = _git(repo, "rev-parse", "HEAD")
    capture_project_git_start(run, repo)  # Resume keeps the original start.
    capture_project_git_end(run, repo)
    _git(repo, "switch", "main")
    _git(repo, "branch", "-D", "editor")
    _git(repo, "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-m", "later project change")
    history = project_git_history(project["id"], manager, sessions, run_id=run_id, ref="editor")
    assert not history["hasMore"]
    commit, = history["commits"]
    assert commit["id"] == editor and commit["parents"] == [original] and commit["runIds"] == [run_id]
    assert project_git_history(project["id"], manager, sessions, run_id=run_id, ref="main")["commits"] == []


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required to read local history")
def test_project_history_handles_unconfigured_unborn_and_unknown_projects(tmp_path):
    manager, sessions = _store(tmp_path)
    project = sessions.create_project("空项目")
    assert project_git_history(project["id"], manager, sessions) == {
        "available": False, "defaultRef": None, "refs": [], "commits": [], "hasMore": False,
    }
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    manager.project_tasks.bind(project["id"], str(repo))
    result = project_git_history(project["id"], manager, sessions)
    assert result["available"] and result["commits"] == [] and not result["hasMore"]
    with pytest.raises(LookupError):
        project_git_history("p-ffffffff", manager, sessions)


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required to read local history")
def test_project_graph_across_branches_and_changed_paths(tmp_path):
    manager, sessions = _store(tmp_path)
    project = sessions.create_project("图谱")
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "tester")
    _git(repo, "config", "user.email", "tester@example.invalid")
    _git(repo, "config", "commit.gpgSign", "false")
    manager.project_tasks.bind(project["id"], str(repo))

    def query(text):
        return _git_history(SimpleNamespace(path=f"/projects/{project['id']}/git-history?{text}"),
                            manager, sessions, project["id"])

    assert query("allBranches=1")["commits"] == []
    (repo / "readme").write_text("base", encoding="utf-8")
    _git(repo, "add", "readme")
    _git(repo, "commit", "-m", "initial")
    initial = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-c", "feature")
    (repo / "分支 文件.txt").write_text("feature", encoding="utf-8")
    _git(repo, "add", "分支 文件.txt")
    _git(repo, "commit", "-m", "feature")
    feature = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "main")
    _git(repo, "commit", "--allow-empty", "-m", "main")
    main = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "--detach", initial)
    _git(repo, "commit", "--allow-empty", "-m", "detached")
    detached = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "tag-only", detached)
    assert [row["id"] for row in query("")["commits"]] == [detached, initial]
    all_ids = [row["id"] for row in query("allBranches=1")["commits"]]
    assert set(all_ids) == {detached, main, feature, initial} and all_ids[-1] == initial
    assert query("allBranches=1&limit=2&offset=2")["commits"][0]["id"] == all_ids[2]
    assert query("commit=" + initial)["changes"] == [{"path": "readme", "status": "A"}]
    assert query("commit=" + detached) == {"commit": query("")["commits"][0], "changes": [], "total": 0, "hasMore": False}
    _git(repo, "switch", "main")
    _git(repo, "merge", "--no-ff", "feature", "-m", "merge")
    merge = _git(repo, "rev-parse", "HEAD")
    detail = query("commit=" + merge)
    assert detail["commit"] == query("")["commits"][0]
    assert detail["commit"]["parents"] == [main, feature]
    assert detail["changes"] == [{"path": "分支 文件.txt", "status": "A"}]
    assert detail["total"] == 1 and not detail["hasMore"]
    assert detached not in {row["id"] for row in query("allBranches=1")["commits"]}
    for invalid in ("allBranches=1&ref=main", "allBranches=1&runId=run", "allBranches=maybe",
                    "commit=" + detached, "commit=HEAD", "commit=" + merge + "&ref=main"):
        with pytest.raises(ValueError):
            query(invalid)


@pytest.mark.skipif(not shutil.which("git"), reason="Git is required to read local history")
def test_runtime_worktree_file_patch_is_scoped_to_the_exact_project_and_commit(tmp_path):
    from urllib.parse import urlencode

    from forchat.project_working_directory import prepare_project_snapshot

    manager, sessions = _store(tmp_path)
    project = sessions.create_project("项目")["id"]
    source = (tmp_path / "local").resolve()
    source.mkdir()
    manager.project_tasks.bind(project, str(source))
    run_id = "project-maintenance-123abc"
    run = manager.runs_root / run_id
    run.mkdir(parents=True)
    discussion = sessions.create("讨论", project, "项目")
    sessions.attach_run(discussion["id"], run_id)
    marker = run / "project-workspace.json"
    marker.write_text(json.dumps({"source":str(source),"mode":"snapshot"}), encoding="utf-8")
    log = EventLog(run)
    log.append("run_resource_limits",seeded_worktrees=True)
    log.close()

    with prepare_project_snapshot(source, run_id) as repo:
        repo.mkdir()
        path = "测试 [1].md"
        (repo / path).write_bytes("V1\n".encode())
        initialize_snapshot_repository(repo)
        seed = _git(repo, "rev-parse", "HEAD")
        (repo / path).write_bytes("V2\n".encode())
        (repo / ".env").write_text("PRIVATE_DATA", encoding="utf-8")
        (repo / "data.bin").write_bytes(b"\x00a\x00b")
        (repo / "long.txt").write_text("x"*300000, encoding="utf-8")
        _git(repo, "add", "-f", "--", path, ".env", "data.bin", "long.txt")
        _git(repo, "commit", "-m", "第二版")
        head = _git(repo, "rev-parse", "HEAD")
        (repo / path).write_text("local unrelated work", encoding="utf-8")

    def query(**params):
        url = "/projects/" + project + "/git-history?" + urlencode(params)
        return _git_history(SimpleNamespace(path=url), manager, sessions, project)

    assert query(runId=run_id)["commits"][0]["id"] == head
    record = query(runId=run_id, commit=head)
    assert record["commit"]["runIds"] == [run_id]
    data = query(runId=run_id, commit=head, file=path)
    assert data["path"] == path and data["commit"] == head
    assert "-V1\n+V2" in data["patch"] and "unrelated" not in data["patch"]
    for forbidden in (".env","data.bin","long.txt","../local","*","测试 1.md"):
        with pytest.raises(ValueError):
            query(runId=run_id, commit=head, file=forbidden)
    with pytest.raises(ValueError):
        query(runId=run_id, commit=seed)
    with pytest.raises(ValueError):
        query(commit=head, file=path)
    with pytest.raises(ValueError):
        query(runId="another", commit=head, file=path)
    marker.write_text(json.dumps({"source":str(tmp_path),"mode":"snapshot"}), encoding="utf-8")
    with pytest.raises(ValueError):
        query(runId=run_id, commit=head, file=path)
