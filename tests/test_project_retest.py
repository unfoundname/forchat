from pathlib import Path

import pytest

from forchat.project_retest import empty_workspace


def test_fresh_workspace_keeps_original_tree_outside_run(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    (root / "source.ts").write_text("previous")
    with empty_workspace(root, tmp_path / "runs", tmp_path / "sessions") as saved:
        assert not list(root.iterdir())
        (root / "source.ts").write_text("new")
    assert (saved / ".git").is_dir()
    assert (saved / "source.ts").read_text() == "previous"
    assert (root / "source.ts").read_text() == "new"


def test_failed_rotation_restores_already_moved_entries(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    for name in ("a", "b"):
        (root / name).touch()
    rename = Path.rename
    attempts = []
    def fail_second(path, dest):
        if path.parent == root:
            attempts.append(path)
            if len(attempts) == 2:
                raise PermissionError("locked")
        return rename(path, dest)
    monkeypatch.setattr(Path, "rename", fail_second)
    with pytest.raises(PermissionError), empty_workspace(root, tmp_path/"runs", tmp_path/"sessions"):
        pytest.fail("partial rotation reached launch")
    assert sorted(p.name for p in root.iterdir()) == ["a","b"]
