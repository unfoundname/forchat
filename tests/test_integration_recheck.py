"""Integration verification always uses the requested Git revision and its frozen inputs."""
import pytest

from forchat import integration_recheck as integration
from forchat.integration_workers import original_team
from forchat.primitives import EventLog
from test_project_worktree_delivery import git, init_repo


def test_stage_preserves_live_files_and_restores_only_missing_scaffold(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text("{}", "utf8")
    init_repo(repo, "package.json")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "vitest.config.ts").write_text("from scaffold", "utf8")
    git(repo, "add", "--", "vitest.config.ts")
    git(repo, "-c", "user.name=QA", "-c", "user.email=q@example.org", "commit", "-qm", "scaffold")
    (repo / "package.json").write_text("local changes", "utf8")
    seen = []
    monkeypatch.setattr(integration, "prepare_windows_pnpm", lambda tree, scratch: seen.append(tree))
    _, tree, files = integration.stage(repo, base, tmp_path / "out", "HEAD")
    assert seen == [tree]
    assert (tree / "package.json").read_text() == "{}"
    assert git(tree, "rev-parse", "HEAD") == base
    assert (repo / "package.json").read_text() == "local changes"
    assert (tree / "vitest.config.ts").read_text() == "from scaffold"
    assert sorted(files) == ["package.json", "vitest.config.ts"]


def test_dispatch_keeps_owner_identity_and_rejects_cross_checkout_output(tmp_path):
    log = EventLog(tmp_path)
    log.append("worker_created", worker_id="lead", template="backend_lead")
    log.append("worker_created", worker_id="child", template="project_slice", parent="lead",
               dispatch_preflight={"outputs":["slice/tests/net.spec.ts"],"slice_checkout":"slice"})
    log.close()
    assert original_team(tmp_path) == ("lead", {"child":["tests/net.spec.ts"]})
    log = EventLog(tmp_path)
    log.append("worker_created", worker_id="outsider", template="project_slice", parent="lead",
               dispatch_preflight={"outputs":["elsewhere/test.ts"],"slice_checkout":"slice"})
    log.close()
    with pytest.raises(ValueError):
        original_team(tmp_path)
