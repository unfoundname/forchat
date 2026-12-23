"""File discovery must work in actual run directories, including large refs."""

from forchat.isolation import workspace_scope
from forchat.tools.glob import glob
from forchat.tools.grep import grep
from forchat.tools.read import read


def test_project_head_explains_reftable_pointer_without_changing_file_content(tmp_path):
    import json
    import shutil

    import pytest

    from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository

    if not shutil.which("git"):
        pytest.skip("Git required")
    initialize_snapshot_repository(tmp_path, empty=True)
    branch = GitWorktreeFactory.branch(tmp_path)
    with workspace_scope(tmp_path):
        assert branch in read(".git/HEAD")
        assert json.loads(read(".git/HEAD", format="json"))["text"] == (tmp_path / ".git/HEAD").read_text()


def test_read_directory_lists_visible_entries_without_reading_nested_files(tmp_path):
    (tmp_path / "public.txt").write_text("not file contents", encoding="utf8")
    (tmp_path / "source").mkdir()
    (tmp_path / "source" / "inner.md").touch()
    (tmp_path / ".git").mkdir()
    (tmp_path / ".env").touch()
    with workspace_scope(tmp_path):
        result = read(".")
        assert "public.txt" in result and "source/" in result
        assert all(value not in result for value in ("not file contents", "inner.md", ".env", ".git"))
        assert "public.txt" in read(".", limit=1, format="json") and "source/" in read(".", offset=2)


def test_run_workspace_scan_does_not_ignore_ancestor_runs(tmp_path):
    workspace = tmp_path / ".runs/sample/workspace"
    project = workspace / "projects/example"
    project.mkdir(parents=True)
    (project / "main.py").write_text("visible_marker = True\n", encoding="utf-8")
    (project / "node_modules").mkdir()
    (project / "node_modules/hidden.py").write_text("visible_marker = False", encoding="utf-8")
    with workspace_scope(workspace):
        found = glob("**/*.py", "projects/example")
        assert "main.py" in found and "hidden.py" not in found
        matched = grep("visible_marker", path="projects/example", include="**/*.py")
        assert "main.py" in matched and "hidden.py" not in matched


def test_glob_lists_large_reference_files_but_grep_bounds_content(tmp_path):
    project = tmp_path / ".runs/sample/workspace/projects/example"
    project.mkdir(parents=True)
    (project / "reference.png").write_bytes(b"large_marker" + b"x" * 2_100_000)
    with workspace_scope(project):
        assert "reference.png" in glob("**/*.png")
        assert "large_marker" not in grep("large_marker", path=".", include="**/*")


def test_repository_scan_still_ignores_nested_run_outputs(tmp_path):
    (tmp_path / "visible.py").write_text("yes", encoding="utf-8")
    hidden = tmp_path / ".runs/sample/workspace"
    hidden.mkdir(parents=True)
    (hidden / "hidden.py").write_text("no", encoding="utf-8")
    with workspace_scope(tmp_path):
        found = glob("**/*.py")
        assert "visible.py" in found and "hidden.py" not in found


def test_glob_finds_lock_and_manifest_in_one_call(tmp_path):

    app = tmp_path / "online"
    app.mkdir()
    for name in ("package.json", "pnpm-lock.yaml"):
        (app / name).touch()
    with workspace_scope(tmp_path):
        result = glob("*/{package.json,pnpm-lock.yaml,*.json}")
    assert result.count("package.json") == 1 and "pnpm-lock.yaml" in result


def test_glob_explains_missing_worktree_and_file_search_roots(tmp_path):
    (tmp_path / "entry.ts").touch()
    with workspace_scope(tmp_path):
        assert "搜索起点是文件" in glob("*.ts", "entry.ts")
        missing = glob("*.ts", ".worktrees/truncated-tree")
        assert "搜索起点目录不存在" in missing and "省略 path" in missing


def test_glob_trailing_recursive_wildcard_lists_files(tmp_path):
    browser = tmp_path / "checks" / "browser"
    browser.mkdir(parents=True)
    (browser / "receipt.json").touch()
    with workspace_scope(tmp_path):
        assert "receipt.json" in glob("checks/**")


def test_exact_dependency_manifest_is_locatable_without_recursing_caches(tmp_path):
    dependency = tmp_path / "node_modules" / "example"
    dependency.mkdir(parents=True)
    (dependency / "package.json").touch()
    (dependency / ".env").touch()
    with workspace_scope(tmp_path):
        assert "命中 1 个文件" in glob("node_modules/example/package.json")
        assert "命中" not in glob("node_modules/example/.env")
        assert "命中" not in glob("**/package.json")
        assert "跳过" in glob(".worktrees/**/verify/*.png")


def test_recursive_glob_prunes_old_worktrees_before_visiting_entries(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    visited = []
    scan = os.scandir
    def logged_scan(path):
        visited.append(Path(path))
        return scan(path)
    for child in (".worktrees/old", "node_modules/pkg", "src/test", "test"):
        sub = tmp_path/child
        sub.mkdir(parents=True)
        (sub/"file.ts").touch()
    monkeypatch.setattr(os,"scandir",logged_scan)
    with workspace_scope(tmp_path):
        found = glob("**/test/*.ts")
        assert found.count("file.ts") == 2
        assert "file.ts" not in glob(".worktrees/**/*")
        assert not {tmp_path/".worktrees", tmp_path/"node_modules"}.intersection(visited)
        assert "file.ts" in glob("**/*.ts", path=".worktrees/old")


def test_glob_and_grep_respect_protected_files_when_searching_directories(tmp_path):
    (tmp_path / "report.md").write_text("example public", encoding="utf8")
    (tmp_path / ".ENV").write_text("example protected", encoding="utf8")
    (tmp_path / "signing.key").write_text("example protected", encoding="utf8")
    with workspace_scope(tmp_path):
        found = glob("**/*")
        hits = grep("example")
        assert "report.md" in found and "report.md" in hits
        assert ".ENV" not in found and "signing.key" not in found
        assert "protected" not in hits
        assert "敏感路径" in grep("example", path=".ENV")


def test_grep_accepts_braced_unicode_ranges_without_changing_escaped_literals(tmp_path):
    source = tmp_path / "chat.tsx"
    source.write_text("message = '\U0001f600'\n" + r"literal = '\x{1F600}'" + "\n", encoding="utf8")
    with workspace_scope(tmp_path):
        matches = grep(r"[\x{1F300}-\x{1FAFF}\x{2700}-\x{27BF}]", path=source.name)
        assert "message =" in matches and "literal =" not in matches
        literal = grep(r"\\x\{1F600\}", path=source.name)
        assert "literal =" in literal and "message =" not in literal
        assert "不是合法正则" in grep(r"\x{110000}", path=source.name)
