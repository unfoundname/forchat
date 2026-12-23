"""Root Git writes take new integration evidence while preserving intact slice receipts."""

import json
from threading import RLock
from types import SimpleNamespace

import pytest
from test_project_worktree_delivery import git as raw_git

from forchat.isolation import workspace_scope
from forchat.primitives.check_receipt import bind_check_receipt
from forchat.primitives.git_args import git_query, powershell_inspection
from forchat.primitives.store import EventLog
from forchat.tools.git import git
from forchat.tools.run_checks import run_checks
from forchat.workflows.dispatch_paths import worker_tool_paths
from forchat.workflows.runtime_tool_effects import (
    _successful_root_checkout_write,
    record_tool_effects,
)
from forchat.worktree import GitWorktreeFactory, initialize_snapshot_repository


def _worker(repo, name, tree, *, directory_field="slice_checkout", baseline=()):
    relative = tree.relative_to(repo)
    candidate = (relative / "view.txt").as_posix()
    scope = {"checks": [{"script": (relative / "check.py").as_posix(), "cwd": relative.as_posix()}],
             "candidate_files": [candidate], "baseline_files": list(baseline)}
    with workspace_scope(repo):
        result = run_checks(**scope)
    receipt = bind_check_receipt(repo, scope, scope, result)
    assert receipt is not None and receipt.current()
    return SimpleNamespace(id=name, parent_id="root" if name != "root" else None, template="worker",
                           delivery=1, dispatch_preflight={directory_field: relative.as_posix()},
                           checks_passed=True, check_receipt=receipt, hygiene_passed=True,
                           workspace_check=None, write_count=0, written_paths=[], pending_repair=None)


@pytest.mark.parametrize("operation", ["merge", "add-and-commit"])
def test_root_git_writes_keep_only_current_receipts_in_registered_checkouts(tmp_path, operation):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "check.py").write_text("from pathlib import Path\nassert Path('view.txt').is_file()\n", encoding="utf8")
    (repo / "view.txt").write_text("original view\n", encoding="utf8")
    (repo / "shared.txt").write_text("original shared proof\n", encoding="utf8")
    initialize_snapshot_repository(repo)
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    call = factory.target_root / "call"
    favorites = factory.target_root / "favorites"
    factory.ensure_slice(call, repo)
    factory.ensure_slice(favorites, repo)
    (call / "view.txt").write_text("call revised\n", encoding="utf8")
    raw_git(call, "add", "--", "view.txt")
    raw_git(call, "commit", "-m", "Implement call")
    root = _worker(repo, "root", repo)
    call_author = _worker(repo, "call-author", call)
    favorites_review = _worker(repo, "favorites-review", favorites, directory_field="tool_directory")
    stale = _worker(repo, "stale-review", call, baseline=(".worktrees/call/shared.txt",))
    (call / "shared.txt").write_text("changed child baseline\n", encoding="utf8")
    shared = _worker(repo, "shared-proof", favorites, baseline=("shared.txt",))
    impostor = factory.target_root / "not-linked"
    impostor.mkdir()
    (impostor / "check.py").write_bytes((repo / "check.py").read_bytes())
    (impostor / "view.txt").write_bytes((repo / "view.txt").read_bytes())
    (impostor / ".git").write_text("gitdir: ../../.git\n", encoding="utf8")
    unregistered = _worker(repo, "unregistered", impostor)
    signed = {w.id: w.check_receipt for w in (call_author, favorites_review)}
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=repo), shared_workspace=True,
                              worktree_factory=factory, _lock=RLock(),
                              wf=SimpleNamespace(workers={"worker": SimpleNamespace(required_review=True)}),
                              workers={w.id: w for w in (root, call_author, favorites_review, stale, shared, unregistered)})
    runtime.log = EventLog(tmp_path / "run")
    try:
        if operation == "merge":
            args = {"args": ["merge", "--no-ff", "-m", "Merge approved call slice", factory.branch(call)]}
            expected = "call revised\n"
        else:
            expected = "root revised\n"
            (repo / "view.txt").write_text(expected, encoding="utf8")
            args = {"args": ["add", "--", "view.txt"]}
        with workspace_scope(repo):
            result = git(**args)
        assert not result.startswith(("错误：", "[exit code"))
        assert (repo / "view.txt").read_text(encoding="utf8") == expected
        assert (favorites / "view.txt").read_text(encoding="utf8") == "original view\n"
        record_tool_effects(runtime, root, "git", result, args)
        if operation == "add-and-commit":
            args = {"args": ["commit", "-m", "Update integration view", "-m", "Only the root checkout changed"]}
            with workspace_scope(repo):
                result = git(**args)
            assert not result.startswith(("错误：", "[exit code"))
            record_tool_effects(runtime, root, "git", result, args)
        for worker in (call_author, favorites_review):
            assert worker.check_receipt is signed[worker.id] and worker.checks_passed is True
        for worker in (root, stale, shared, unregistered):
            assert worker.check_receipt is None and worker.checks_passed is None
        assert {e["worker_id"] for e in runtime.log.query(type="checks_preserved")} == set(signed)
        writes = 1 if operation == "merge" else 2
        assert [e["worker_id"] for e in runtime.log.query(type="review_inputs_changed")] == [root.id] * writes
    finally:
        runtime.log.close()


def test_successful_slice_file_checkout_does_not_discard_sibling_review(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "check.py").write_text("assert True\n", encoding="utf8")
    (repo / "view.txt").write_text("original\n", encoding="utf8")
    initialize_snapshot_repository(repo)
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    favorites = factory.target_root / "favorites"
    history = factory.target_root / "history"
    factory.ensure_slice(favorites, repo)
    factory.ensure_slice(history, repo)
    (favorites / "view.txt").write_text("changed\n", encoding="utf8")
    author = _worker(repo, "favorites", favorites)
    same_tree = _worker(repo, "favorites-review", favorites, directory_field="tool_directory")
    other_tree = _worker(repo, "history-review", history, directory_field="tool_directory")
    signed = other_tree.check_receipt
    log = EventLog(tmp_path / "run")
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=repo), shared_workspace=True,
                              worktree_factory=factory, _lock=RLock(), log=log,
                              wf=SimpleNamespace(workers={"worker": SimpleNamespace(required_review=True)}),
                              workers={w.id: w for w in (author, same_tree, other_tree)})
    try:
        args = {"args": ["checkout", "HEAD", "--", "view.txt"], "cwd": favorites.relative_to(repo).as_posix()}
        with workspace_scope(repo):
            result = git(**args)
        assert not result.startswith(("错误：", "[exit code"))
        assert (favorites / "view.txt").read_text(encoding="utf8") == "original\n"
        record_tool_effects(runtime, author, "git", result, args)
        assert author.check_receipt is None and same_tree.check_receipt is None
        assert other_tree.check_receipt is signed and signed.current() and other_tree.checks_passed
    finally:
        log.close()


@pytest.mark.parametrize(("args", "allowed_inspection"), [
    (["rev-parse", "HEAD", "--abbrev-ref", "HEAD", "status", "--porcelain"], False),
    (["rev-parse", "HEAD", "status", "--short"], True),
])
def test_failed_rev_parse_in_sibling_worktree_preserves_scoped_receipt(tmp_path, args, allowed_inspection):
    assert git_query(args) is allowed_inspection
    if not allowed_inspection:
        assert powershell_inspection("git " + " ".join(args)) is None

    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "check.py").write_text("from pathlib import Path\nassert Path('view.txt').read_text() == 'checked'\n",
                                   encoding="utf-8")
    (repo / "view.txt").write_text("checked", encoding="utf-8")
    initialize_snapshot_repository(repo)
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    author_tree, reviewer_tree = (factory.target_root / name for name in ("author", "reviewer"))
    for tree in (author_tree, reviewer_tree):
        factory.ensure_slice(tree, repo)
    author = _worker(repo, "author", author_tree)
    reviewer = _worker(repo, "reviewer", reviewer_tree, directory_field="tool_directory")
    signed = {worker.id: worker.check_receipt for worker in (author, reviewer)}
    log = EventLog(tmp_path / "run")
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=repo), shared_workspace=True, _lock=RLock(), log=log,
                              workers={worker.id: worker for worker in (author, reviewer)}, worktree_factory=factory,
                              wf=SimpleNamespace(workers={"worker": SimpleNamespace(required_review=True)}))
    try:
        arguments = {"args": args, "cwd": author_tree.relative_to(repo).as_posix()}
        with workspace_scope(repo):
            result = git(**arguments)
        assert result.startswith("[exit code "), result
        record_tool_effects(runtime, author, "git", result, arguments)
        for worker in (author, reviewer):
            assert worker.check_receipt is signed[worker.id] and worker.checks_passed is True
            assert worker.check_receipt.current()
        assert not any(event["type"] in {"checks_invalidated", "review_inputs_changed"} for event in log.read())
    finally:
        log.close()


@pytest.mark.parametrize("layout", ["same-checkout", "nested-checkout"])
@pytest.mark.parametrize("edit", [None, "view.txt", "check.py"])
def test_slice_git_add_preserves_independent_receipt_only_while_current(tmp_path, layout, edit):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "check.py").write_text("assert True\n", encoding="utf8")
    (repo / "view.txt").write_text("initial view\n", encoding="utf8")
    (repo / "notes.md").write_text("initial notes\n", encoding="utf8")
    initialize_snapshot_repository(repo)
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    frontend = factory.target_root / "frontend"
    factory.ensure_slice(frontend, repo)
    call = frontend / ".worktrees" / "call" if layout == "nested-checkout" else frontend
    if call != frontend:
        factory.ensure_slice(call, frontend)
    actor = _worker(repo, "author", frontend)
    reviewer = _worker(repo, "call-review", call, directory_field="tool_directory")
    receipt = reviewer.check_receipt
    unscoped = _worker(repo, "unscoped-review", call, directory_field="tool_directory")
    unscoped.check_receipt = None
    unscoped.workspace_check = object()
    (frontend / "notes.md").write_text("additional notes\n", encoding="utf8")
    if edit:
        (call / edit).write_text("changed after verification\n", encoding="utf8")
    log = EventLog(tmp_path / "run")
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=repo), shared_workspace=True,
                              worktree_factory=factory, _lock=RLock(), log=log,
                              wf=SimpleNamespace(workers={"worker": SimpleNamespace(required_review=True)}),
                              workers={worker.id: worker for worker in (actor, reviewer, unscoped)})
    try:
        args = worker_tool_paths(actor.dispatch_preflight, "git", {"args": ["add", "--", "notes.md"]})
        with workspace_scope(repo):
            result = git(**args)
        assert not result.startswith(("错误：", "[exit code")), result
        assert raw_git(frontend, "diff", "--cached", "--name-only") == "notes.md"
        record_tool_effects(runtime, actor, "git", result, args)
        assert reviewer.check_receipt is (None if edit else receipt)
        assert reviewer.checks_passed is (None if edit else True)
        assert unscoped.checks_passed is None and unscoped.workspace_check is None
        event = "checks_invalidated" if edit else "checks_preserved"
        assert reviewer.id in {row["worker_id"] for row in log.query(type=event)}
    finally:
        log.close()


@pytest.mark.parametrize("operation", ["merge", "staged-merge", "delete-temporary-ref", "commit", "failed-fast-forward"])
def test_frontend_git_write_preserves_independent_current_receipts(tmp_path, operation):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "check.py").write_text("assert True\n", encoding="utf8")
    (repo / "view.txt").write_text("original\n", encoding="utf8")
    (repo / "shared.txt").write_text("baseline\n", encoding="utf8")
    (repo / "contacts").mkdir()
    (repo / "contacts" / "README.md").write_text("initial\n", encoding="utf8")
    initialize_snapshot_repository(repo)
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    frontend = factory.target_root / "frontend"
    contacts = frontend / ".worktrees" / "contacts"
    chat = frontend / ".worktrees" / "chat"
    backend = factory.target_root / "backend"
    backend_slice = backend / ".worktrees" / "slice"
    for checkout, origin in ((frontend, repo), (contacts, frontend), (chat, frontend),
                             (backend, repo), (backend_slice, backend)):
        factory.ensure_slice(checkout, origin)

    contact_doc = contacts / "contacts" / "README.md"
    contact_doc.write_text("new contacts documentation\n", encoding="utf8")
    raw_git(contacts, "add", "--", "contacts/README.md")
    raw_git(contacts, "commit", "-m", "Describe the contacts page")
    commit = raw_git(contacts, "rev-parse", "HEAD")
    (frontend / "view.txt").write_text("frontend integration view\n", encoding="utf8")
    raw_git(frontend, "add", "--", "view.txt")
    raw_git(frontend, "commit", "-m", "Integrate the frontend view")
    if operation == "delete-temporary-ref":
        raw_git(frontend, "branch", "tmp/verify-integration", commit)
    if operation == "commit":
        (frontend / "notes.md").write_text("integration notes\n", encoding="utf8")
        raw_git(frontend, "add", "--", "notes.md")

    coordinator = _worker(repo, "frontend", frontend)
    signed = _worker(repo, "backend-slice", backend_slice)
    nested = _worker(repo, "chat", chat)
    same_tree = _worker(repo, "frontend-review", frontend, directory_field="tool_directory")
    dependent = _worker(repo, "cross-checkout", backend_slice,
                        baseline=((frontend / "contacts" / "README.md").relative_to(repo).as_posix(),))
    stale = _worker(repo, "stale", backend_slice,
                    baseline=((backend_slice / "shared.txt").relative_to(repo).as_posix(),))
    (backend_slice / "shared.txt").write_text("new baseline\n", encoding="utf8")
    signed_receipts = {worker.id: worker.check_receipt for worker in (signed, nested)}
    log = EventLog(tmp_path / "run")
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=repo), shared_workspace=True,
                              worktree_factory=factory, _lock=RLock(), log=log,
                              wf=SimpleNamespace(workers={"worker": SimpleNamespace(required_review=True)}),
                              workers={w.id: w for w in (coordinator, signed, nested, same_tree, dependent, stale)})
    try:
        command = {
            "merge": ["merge", commit, "--no-edit"],
            "staged-merge": ["merge", "--no-ff", "--no-commit", commit],
            "delete-temporary-ref": ["branch", "-D", "tmp/verify-integration"],
            "commit": ["commit", "-m", "Record integration notes"],
            "failed-fast-forward": ["merge", "--ff-only", commit],
        }[operation]
        args = worker_tool_paths(coordinator.dispatch_preflight, "git", {"args": command})
        before = {worker.id: worker.check_receipt for worker in runtime.workers.values()}
        head_before = raw_git(frontend, "rev-parse", "HEAD")
        with workspace_scope(repo):
            result = git(**args)
        if operation == "failed-fast-forward":
            assert result.startswith("[exit code 128]"), result
            assert (frontend / "contacts" / "README.md").read_text(encoding="utf8") == "initial\n"
            assert raw_git(frontend, "rev-parse", "HEAD") == head_before
            record_tool_effects(runtime, coordinator, "git", result, args)
            assert all(w.check_receipt is before[w.id] for w in runtime.workers.values())
            assert all(w.check_receipt.current() == (w is not stale) for w in runtime.workers.values())
            assert not log.query(type="checks_invalidated")
            assert not log.query(type="review_inputs_changed")
            return
        else:
            assert not result.startswith(("错误：", "[exit code")), result
        if operation == "merge":
            assert (frontend / "contacts" / "README.md").read_bytes() == contact_doc.read_bytes()
            assert raw_git(frontend, "rev-parse", "HEAD^2") == commit
        if operation == "staged-merge":
            assert (frontend / "contacts" / "README.md").read_bytes() == contact_doc.read_bytes()
            assert raw_git(frontend, "rev-parse", "HEAD") == head_before
            assert raw_git(frontend, "diff", "--cached", "--name-only") == "contacts/README.md"
        if operation == "delete-temporary-ref":
            assert not raw_git(frontend, "branch", "--list", "tmp/verify-integration")
        if operation == "commit":
            assert raw_git(frontend, "show", "HEAD:notes.md") == "integration notes"
            signed_receipts[coordinator.id] = coordinator.check_receipt
        assert all(receipt.current() for receipt in signed_receipts.values())
        record_tool_effects(runtime, coordinator, "git", result, args)
        assert all(worker.check_receipt is signed_receipts[worker.id] and worker.checks_passed
                   for worker in (signed, nested, coordinator) if worker.id in signed_receipts)
        preserved = set(signed_receipts)
        if operation == "commit":
            preserved.remove(signed.id)  # The checkout's Git scope already excludes the sibling.
        assert {e["worker_id"] for e in log.query(type="checks_preserved")} == preserved
        assert {e["worker_id"] for e in log.query(type="checks_invalidated")} == {
            coordinator.id, same_tree.id, dependent.id, stale.id,
        } - set(signed_receipts)
    finally:
        log.close()


@pytest.mark.parametrize("mode", ["registered-owner", "different-registered-owner", "different-stash-form"])
def test_actual_stash_push_preserves_only_a_registered_independent_slice(tmp_path, mode):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "check.py").write_text("from pathlib import Path\nassert Path('view.txt').is_file()\n", encoding="utf8")
    (repo / "view.txt").write_text("original\n", encoding="utf8")
    (repo / "shared.txt").write_text("shared dependency\n", encoding="utf8")
    initialize_snapshot_repository(repo)
    factory = GitWorktreeFactory(repo, repo / ".worktrees")
    favorites, history = (factory.target_root / name for name in ("favorites", "history"))
    factory.ensure_slice(favorites, repo)
    factory.ensure_slice(history, repo)
    (favorites / "view.txt").write_text("local edit\n", encoding="utf8")
    (favorites / "notes.tmp").write_text("untracked edit\n", encoding="utf8")
    owner_path = history if mode == "different-registered-owner" else favorites
    author = _worker(repo, "author", owner_path)
    root = _worker(repo, "root", repo)
    same = _worker(repo, "same-slice", favorites)
    other = _worker(repo, "independent", history, directory_field="tool_directory")
    shared = _worker(repo, "shared-dependency", history, baseline=("shared.txt",))
    signed = other.check_receipt
    log = EventLog(tmp_path / "run")
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=repo), shared_workspace=True,
                              worktree_factory=factory, _lock=RLock(), log=log,
                              wf=SimpleNamespace(workers={"worker": SimpleNamespace(required_review=True)}),
                              workers={w.id: w for w in (author, root, same, other, shared)})
    flag = "-a" if mode == "different-stash-form" else "-u"
    args = {"args": json.dumps(["stash", "push", flag, "-m", "tmp-clamp-selftest"]),
            "cwd": favorites.relative_to(repo).as_posix()}
    try:
        with workspace_scope(repo):
            result = git(**args)
        assert result.startswith("Saved working directory and index state "), result
        assert (favorites / "view.txt").read_text(encoding="utf8") == "original\n"
        assert not (favorites / "notes.tmp").exists()
        record_tool_effects(runtime, author, "git", result, args)
        assert not any(w.check_receipt for w in (author, root, same, shared))
        if mode == "registered-owner":
            assert other.check_receipt is signed and signed.current() and other.checks_passed
            assert [e["worker_id"] for e in log.query(type="checks_preserved")] == [other.id]
        else:
            assert other.check_receipt is None
        assert [e["worker_id"] for e in log.query(type="review_inputs_changed")] == [author.id]
    finally:
        log.close()


@pytest.mark.parametrize(("args", "result", "cwd", "parent"), [
    (["merge", "--no-edit", "forchat/leaf"], "[exit code 1]\nconflict", "", None),
    (["merge", "--abort"], "（无输出）", "", None),
    (["merge", "--squash", "forchat/leaf"], "（无输出）", "", None),
    (["merge", "forchat/leaf", "-m"], "（无输出）", "", None),
    (["merge", "one", "two"], "（无输出）", "", None),
    (["merge", "forchat/leaf"], "（无输出）", "nested", None),
    (["merge", "forchat/leaf"], "（无输出）", "", "root"),
    (["add", "--", "view.txt"], "（无输出）", "nested", None),
    (["add", "--", "view.txt"], "[exit code 1]\nerror", "", None),
    (["commit", "--amend", "--no-edit"], "[test 1234] other", "", None),
])
def test_other_git_effects_do_not_take_root_checkout_write_branch(tmp_path, args, result, cwd, parent):
    (tmp_path / "nested").mkdir()
    factory = GitWorktreeFactory(tmp_path, tmp_path / ".worktrees")
    runtime = SimpleNamespace(workspace=SimpleNamespace(root=tmp_path), shared_workspace=True, worktree_factory=factory)
    worker = SimpleNamespace(id="worker", parent_id=parent)
    assert not _successful_root_checkout_write(runtime, worker, args, cwd, result)
