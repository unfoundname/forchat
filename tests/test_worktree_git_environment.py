"""Git reads and staging use the project's index under the final execution policy."""
from pathlib import Path

import pytest

from forchat import subproc
from forchat.isolation import IsolationPolicy, isolation_scope, workspace_scope
from forchat.project_input import freeze_project, git_entries, is_tracked_file
from forchat.secrets_runtime import secret_scope
from forchat.worktree import git_at


@pytest.mark.parametrize("policy", [None, IsolationPolicy(env="clean")])
def test_project_index_is_local_through_selection_and_staging(tmp_path, monkeypatch, policy):
    host = tmp_path / "host"
    project = tmp_path / "project"
    for repo, tracked in ((host, "ignored.txt"), (project, "kept.txt")):
        repo.mkdir()
        proc = subproc.run(["git", "init", "-q", "--template="], cwd=repo, timeout=10)
        assert proc.returncode == 0, proc.stderr
        (repo / tracked).write_text("tracked", encoding="utf-8")
        assert git_at(repo, "add", "--", tracked, timeout=10).returncode == 0
        proc = git_at(repo, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c",
                      "commit.gpgsign=false", "commit", "-qm", "initial", timeout=10)
        assert proc.returncode == 0, proc.stderr

    host_index = host / ".git" / "index"
    original_index = host_index.read_bytes()
    (project / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (project / "ignored.txt").write_text("local ignored", encoding="utf-8")
    (project / "draft.txt").write_text("local untracked", encoding="utf-8")
    subdir = project / "subfolder"
    subdir.mkdir()
    (subdir / "other.txt").write_text("nested", encoding="utf-8")

    monkeypatch.setenv("GIT_INDEX_FILE", str(host_index))
    monkeypatch.setenv("GIT_DIR", str(host / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(host))
    with isolation_scope(policy), workspace_scope(project, allow_host_paths=policy is not None):
        assert is_tracked_file(project, Path("kept.txt"))
        assert not is_tracked_file(project, Path("ignored.txt"))
        assert git_entries(subdir) == {Path("."), Path("other.txt")}
        frozen = tmp_path / "frozen"
        freeze_project(project, frozen)
        assert (frozen / "kept.txt").is_file()
        assert (frozen / "draft.txt").is_file()
        assert not (frozen / "ignored.txt").exists()
        assert git_at(project, "add", "--", "draft.txt", timeout=10).returncode == 0
        assert is_tracked_file(project, Path("draft.txt"))
    assert host_index.read_bytes() == original_index


def test_git_environment_retains_sandbox_limits_and_scoped_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIVATE_API_KEY", "host-only")
    policy = IsolationPolicy(env="clean", timeout_seconds=7, memory_mb=128)

    class ObservedLaunch(Exception):
        pass

    def check_launch(cmd, **options):
        env = options["env"]
        assert options["sandbox"] and not options["scrub"]
        assert options["memory_mb"] == 128
        assert env["FORCHAT_SANDBOX"] == "acl"
        assert env["FORCHAT_SANDBOX_WORKSPACE"] == str(tmp_path)
        assert float(env["FORCHAT_ISOLATION_TIMEOUT"]) == 7
        assert "PRIVATE_API_KEY" not in env
        assert env["SCOPED_API_KEY"] == "granted"
        assert not any(name.upper().startswith("GIT_") for name in env)
        raise ObservedLaunch

    monkeypatch.setattr(subproc.exec_mod, "spawn", check_launch)
    with isolation_scope(policy), secret_scope({"SCOPED_API_KEY": "granted", "GIT_INDEX_FILE": "outside"}):
        with pytest.raises(ObservedLaunch):
            git_at(tmp_path, "status", timeout=10)
