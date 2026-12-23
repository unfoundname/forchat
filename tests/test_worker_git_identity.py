"""A managed Git commit uses a project identity or a host-provided default."""

import pytest

from forchat import subproc
from forchat.isolation import workspace_scope
from forchat.tools.git import git
from forchat.worktree import GitWorktree, git_at


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "clean-home"
    home.mkdir()
    for key in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(home))
    monkeypatch.delenv("EMAIL", raising=False)
    root = tmp_path / "project"
    root.mkdir()
    created = subproc.run(["git", "init", "-q", "--template="], cwd=root, timeout=10)
    assert created.returncode == 0, created.stderr
    (root / "candidate.txt").write_text("verified\n", encoding="utf-8")
    with workspace_scope(root):
        assert not git(["add", "--", "candidate.txt"]).startswith(("错误：", "[exit code"))
        yield root


def _git(root, *args):
    result = git_at(root, *args, timeout=10)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _identities(project):
    return _git(project, "show", "-s", "--format=%an <%ae>|%cn <%ce>", "HEAD")


def test_commit_uses_a_local_only_default_in_an_unconfigured_project(project):
    config = project / ".git" / "config"
    original = config.read_bytes()
    assert git(["-c", "user.name=Untrusted", "commit", "-m", "attempt"]).startswith("错误：")
    actual = git('["commit", "-m", "first", "-m", "details"]')
    assert not actual.startswith(("错误：", "[exit code")), actual
    assert _identities(project) == "ForChat <run@forchat.invalid>|ForChat <run@forchat.invalid>"
    assert config.read_bytes() == original
    assert _git(project, "show", "-s", "--format=%B", "HEAD") == "first\n\ndetails"


def test_commit_keeps_configured_generic_and_role_specific_identity(project):
    _git(project, "config", "user.name", "Configured Project")
    _git(project, "config", "user.email", "project@example.invalid")
    _git(project, "config", "author.name", "Configured Author")
    _git(project, "config", "committer.email", "committer@example.invalid")
    actual = git(["commit", "-m", "existing identity"])
    assert not actual.startswith(("错误：", "[exit code")), actual
    assert _identities(project) == (
        "Configured Author <project@example.invalid>|Configured Project <committer@example.invalid>"
    )


def test_commit_keeps_role_specific_identity_when_generic_identity_is_absent(project):
    _git(project, "config", "author.name", "Configured Author")
    _git(project, "config", "author.email", "author@example.invalid")
    _git(project, "config", "committer.name", "Configured Committer")
    actual = git(["commit", "-m", "partial identity"])
    assert not actual.startswith(("错误：", "[exit code")), actual
    assert _identities(project) == (
        "Configured Author <author@example.invalid>|Configured Committer <run@forchat.invalid>"
    )


def test_commit_respects_explicit_identity_configuration_only(project):
    _git(project, "config", "user.useConfigOnly", "true")
    actual = git(["commit", "-m", "require repository identity"])
    assert actual.startswith("[exit code 128]"), actual
    assert git_at(project, "rev-parse", "--verify", "HEAD", timeout=10).returncode != 0


def test_commit_uses_the_bound_linked_worktree_identity(project):
    _git(project, "config", "user.name", "Root Owner")
    _git(project, "config", "extensions.worktreeConfig", "true")
    assert not git(["commit", "-m", "root"]).startswith(("错误：", "[exit code"))
    initial = _git(project, "rev-parse", "HEAD")
    checkout = GitWorktree.create(project, project.parent / "linked", branch="slice").path
    _git(checkout, "config", "--worktree", "user.name", "Slice Owner")
    with workspace_scope(checkout):
        actual = git(["commit", "--allow-empty", "-m", "slice"])
    assert not actual.startswith(("错误：", "[exit code")), actual
    assert _identities(checkout) == "Slice Owner <run@forchat.invalid>|Slice Owner <run@forchat.invalid>"
    assert _git(project, "rev-parse", "HEAD") == initial
