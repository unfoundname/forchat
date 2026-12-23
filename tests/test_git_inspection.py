import json


def test_git_reads_one_committed_file_size(tmp_path) -> None:
    from forchat import registry, tools  # noqa: F401
    from forchat.isolation import workspace_scope
    from forchat.worktree import initialize_snapshot_repository

    (tmp_path / "README.md").write_bytes(b"Hello Git\n")
    initialize_snapshot_repository(tmp_path)
    with workspace_scope(tmp_path):
        for args in (["ls-tree", "-l", "HEAD", "README.md"],
                     ["ls-tree", "-l", "HEAD"],
                     ["ls-tree", "--long", "HEAD", "--", "README.md"]):
            result = registry.execute("git", json.dumps({"args": args}))
            assert result.split()[-2:] == ["10", "README.md"], result
        result = registry.execute("git", json.dumps({"args": ["ls-tree", "-l", "HEAD", "--", "../README.md"]}))
        assert result.startswith("错误："), result
        assert registry.execute("git", json.dumps({"args": ["cat-file", "-s", "HEAD:README.md"]})) == "10"
        assert registry.execute("git", json.dumps({"args": ["cat-file", "-t", "HEAD"]})) == "commit"
        assert registry.execute("git", json.dumps({"args": ["cat-file", "-t", "HEAD:README.md"]})) == "blob"
        assert registry.execute("git", json.dumps({"args": ["merge-base", "--is-ancestor", "HEAD", "HEAD"]})) == "（无输出）"
        result = registry.execute("git", json.dumps({"args": ["--no-pager", "log", "--oneline", "-1"]}))
        assert "Frozen project input" in result
        for args in (["cat-file", "--batch"], ["cat-file", "-s", "HEAD:../README.md"], ["cat-file", "-t", "--batch"],
                     ["merge-base", "--octopus", "HEAD", "HEAD"], ["--no-pager", "reset", "--hard"]):
            assert registry.execute("git", json.dumps({"args": args})).startswith("错误：")


def test_ls_tree_allows_listing_flags_on_either_side_of_the_ref(tmp_path) -> None:
    from forchat import registry, tools  # noqa: F401
    from forchat.isolation import workspace_scope
    from forchat.primitives.git_args import git_query
    from forchat.worktree import initialize_snapshot_repository

    (tmp_path / "README.md").write_bytes(b"Hello Git\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_bytes(b"Guide\n")
    initialize_snapshot_repository(tmp_path)
    with workspace_scope(tmp_path):
        for args, expected in (
            (["ls-tree", "-r", "HEAD", "--name-only"], "README.md\ndocs/guide.md"),
            (["ls-tree", "HEAD", "--name-only", "-r", "--", "docs"], "docs/guide.md"),
            (["ls-tree", "HEAD", "README.md", "--name-only"], "README.md"),
        ):
            assert git_query(args)
            assert registry.execute("git", json.dumps({"args": args})) == expected
        for args in (
            ["ls-tree", "HEAD", "--name-only", "../README.md"],
            ["ls-tree", "HEAD", "--name-only", "--", "C:/outside"],
            ["ls-tree", "HEAD", "--", "--name-only"],
            ["ls-tree", "HEAD", "--format=%(objectname)"],
            ["ls-tree", "--name-only", "HEAD:README.md"],
            ["ls-tree", "--name-only"],
        ):
            assert not git_query(args)
            assert registry.execute("git", json.dumps({"args": args})).startswith("错误：")
