"""Delivery commands bind the input revision, while acceptance always runs on the final tree."""

import shutil

import pytest
from test_requirement_coordinator import _run
from test_requirement_driven import _report, _scope, _write_and_commit

from forchat.workflows.delivery.delivery_commands import delivery_plan, pending_delivery_problem

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git worktrees")
FILES = ["release/app.exe", "release/app.zip", "release/packaging.json"]
PACKAGE = ["python", "pack.py"]
RUN = ("bash", {"command": PACKAGE})
CHECK = ("run_checks", {"check_scope": _scope("deliver", "src/app.txt")})
REPORT = _report("deliver")
PREPARE = (
    "dispatch",
    {"children": [{"task": "Build release", "acceptance_cases": ["deliver"]}], "wait": True},
)
REVIEW = (
    "dispatch",
    {"children": [{"template": "reviewer", "task": "Independently check the release"}], "wait": True},
)
PATCH = ("send", {"worker_id": "n002-work", "message": "Update the documentation and check the result."})
WAIT = ("wait", {})
END = ("report", {"summary": "Stop before independent review", "verdict": "FAIL"})


def owner(*, inputs=None):
    files = {
        ".gitignore": "release/\n",
        "src/app.txt": "first",
        "README.md": "Install this application.\n",
        "pack.py": """from pathlib import Path
d=Path("release")
d.mkdir(exist_ok=True)
v=Path("src/app.txt").read_text()
for file in ("app.exe","app.zip","packaging.json"):
    (d/file).write_text(v)
with (d/'count').open('a') as f: f.write('x')
""",
        "test_deliver.py": """from pathlib import Path
if Path('release').is_dir():
    assert Path('release/app.zip').read_text()==Path('src/app.txt').read_text()
""",
    }
    offer = {"command": PACKAGE, "outputs": FILES}
    if inputs is not None:
        offer["inputs"] = inputs
    return [
        _write_and_commit("implement", files),
        [CHECK],
        [("report", {**REPORT[1], "delivery_commands": [offer]})],
    ]


def correction(changed):
    return [_write_and_commit("update", changed), [CHECK], [REPORT]]


def test_readme_only_merge_preserves_all_outputs_without_publishing_hashes_in_source(tmp_path):
    note = {"README.md": "Install instructions. See [build record](release/packaging.json).\n"}
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[PREPARE], [RUN], [PATCH], [WAIT], [RUN], [CHECK], [REVIEW], [REPORT]],
            "n002-work": [*owner(), *correction(note)],
            "n003-reviewer": [[("run_checks", {})], [REPORT]],
        },
    )
    try:
        assert (rt.workspace.root / "release/count").read_text() == "x"
        assert root.report.verdict == "PASS" and not pending_delivery_problem(rt, root)
        prior, current = rt.log.query(type="slice_merged")
        (kept,) = current["retained_builds"]
        assert kept["built_at"] == prior["target"] and kept["commit"] == current["previous"]
        assert set(kept["outputs"]) == set(FILES)
        reviewer = rt.workers["n003-reviewer"]
        assert reviewer.report.verdict == "PASS"
        assert set(FILES) <= set(reviewer.check_receipt.candidates)
        assert len(rt.log.query(type="command_outputs_reused")) == 1
        import json
        (reused,) = [row for row in rt.log.iter_events("tools") if row.get("reused") and row["type"]=="tool_result"]
        details = json.loads(reused["result"])
        assert details["built_at"] == prior["target"] and details["verified_at"] == current["target"]
        assert not delivery_plan(rt, root).pending
    finally:
        rt.log.close()


@pytest.mark.parametrize("uses_readme", ["declared", "script"])
def test_a_document_that_is_a_build_input_forces_a_new_build(tmp_path, uses_readme):
    steps = owner(inputs=["src", "README.md"] if uses_readme == "declared" else None)
    if uses_readme == "script":
        pack = next(v for t, v in steps[0] if v.get("path") == "pack.py")
        pack["content"] += "\n(d/'app.exe').write_bytes(Path('README.md').read_bytes())\n"
    note = {"README.md": "New installation instructions. Link to release/packaging.json.\n"}
    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[PREPARE], [RUN], [PATCH], [WAIT], [RUN], [END]],
            "n002-work": [*steps, *correction(note)],
        },
    )
    try:
        assert (rt.workspace.root / "release/count").read_text() == "xx"
        assert not rt.log.query(type="command_outputs_reused")
        if uses_readme == "script":
            assert (rt.workspace.root / "release/app.exe").read_text() == note["README.md"]
    finally:
        rt.log.close()


@pytest.mark.parametrize("what", ["source", "manual", "lock", "deleted", "tampered"])
def test_any_changed_material_input_or_missing_output_invalidates_a_build(tmp_path, what):
    from forchat.workflows.delivery.delivery_inputs import build_signature, retained_proof
    from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository

    folder = tmp_path / "app"
    folder.mkdir()
    sources = {"src/shipping.ts": "code", "ui/help.md": "manual", "package-lock.json": "lock"}
    for path, text in sources.items():
        (folder / path).parent.mkdir(exist_ok=True)
        (folder / path).write_text(text)
    initialize_snapshot_repository(folder)

    def key():
        return build_signature(folder, GitWorktreeFactory.revision(folder), PACKAGE)

    commit = GitWorktreeFactory.revision(folder)
    signature = key()
    assert signature
    outputs = {f: "a" * 64 for f in FILES}
    original = {
        "commit": commit,
        "argv": PACKAGE,
        "outputs": outputs,
        "exit_code": 0,
        "input_sha256": signature,
    }
    observed = outputs.copy()
    if what == "deleted":
        observed.pop(FILES[-1])
    elif what == "tampered":
        observed[FILES[0]] = "0" * 64
    else:
        path = {"source": "src/shipping.ts", "manual": "ui/help.md", "lock": "package-lock.json"}[what]
        (folder / path).write_text("changed")
        assert git_at(folder, "commit", "-am", "change", timeout=10).returncode == 0
    assert not retained_proof(original, commit, key(), observed)


def test_a_tampered_companion_file_prevents_a_repeat_from_becoming_a_cache_hit(tmp_path):
    count = tmp_path / "project/release/count"
    marker = tmp_path / "project/release/packaging.json"
    changed = []

    def replace_output(_system):
        if count.exists() and not changed:
            marker.write_text("outside change")
            changed.append(True)

    rt, root = _run(
        tmp_path,
        {
            "n001-root": [[PREPARE], [RUN], [RUN], [CHECK], [REVIEW], [REPORT]],
            "n002-work": owner(),
            "n003-reviewer": [[("run_checks", {})], [REPORT]],
        },
        before_turn=replace_output,
    )
    try:
        assert root.report.verdict == "PASS" and changed
        assert not rt.log.query(type="command_outputs_reused")
        assert count.read_text() == "xx" and marker.read_text() == "first"
    finally:
        rt.log.close()


def test_partial_input_list_cannot_hide_other_tracked_sources_and_assets(tmp_path):
    from forchat.workflows.delivery.delivery_inputs import build_signature
    from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository

    root = tmp_path / "app"
    for name in ("main/app.py", "web/src/view.tsx", "web/theme.css", "data/image.bin", "README.md"):
        (root / name).parent.mkdir(exist_ok=True, parents=True)
        (root / name).write_text("before")
    initialize_snapshot_repository(root)

    def sig():
        return build_signature(root, GitWorktreeFactory.revision(root), PACKAGE, ["main"])

    previous = sig()
    assert previous
    for path in ("web/src/view.tsx", "web/theme.css", "data/image.bin", "README.md"):
        (root / path).write_text("after")
        assert git_at(root, "commit", "-am", "edit", timeout=10).returncode == 0
        current = sig()
        assert current and (previous == current) == (path == "README.md"), path
        previous = current

@pytest.mark.parametrize(
    ("rules", "consumed"),
    [
        ("  - '!**/*.md'", False),
        ('  - "!**/*.md"', False),
        ("  - '**/*.md'", True),
        ("  - '!**/*.md'\nextraResources:\n  - README.md", True),
        ("  - '!**/*.md'\n  - docs/manual.md", True),
    ],
)
def test_document_exclusions_are_not_packaged_manuals(tmp_path, rules, consumed):
    from forchat.workflows.delivery.delivery_inputs import build_signature
    from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository

    folder = tmp_path / "app"
    folder.mkdir()
    (folder / "electron-builder.yml").write_text("files:\n  - dist/**/*\n" + rules + "\n", encoding="utf8")
    readme = folder / "README.md"
    readme.write_text("first", encoding="utf8")
    initialize_snapshot_repository(folder)
    before = GitWorktreeFactory.revision(folder)
    readme.write_text("latest", encoding="utf8")
    assert git_at(folder, "commit", "-am", "update instructions", timeout=10).returncode == 0
    after = GitWorktreeFactory.revision(folder)
    command = ["npm", "run", "dist"]
    old = build_signature(folder, before, command)
    new = build_signature(folder, after, command)
    assert old and new and (old != new) == consumed
    assert build_signature(folder, before, command, ["README.md"]) != build_signature(
        folder, after, command, ["README.md"]
    )
