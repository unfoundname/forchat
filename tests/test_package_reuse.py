"""A packaging command may reuse verified outputs across isolated test edits."""

import json
import shutil

import pytest

from forchat.check_evidence import file_fingerprints
from forchat.workflows.delivery.delivery_inputs import build_signature, carry_builds
from forchat.worktree import GitWorktreeFactory, git_at, initialize_snapshot_repository

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="requires Git")
PACK = ["npm", "run", "dist"]
TEST = "tests/feature/login.test.ts"
RULES = "files:\n  - dist/**/*\n  - package.json\n  - '!**/*.md'\n"
PACKAGE = {"main": "dist/index.js", "scripts": {"dist": "node scripts/pack.mjs", "test": "vitest run tests/"}}


def _project(root, **overrides):
    files = {
        "package.json": json.dumps(PACKAGE),
        "package-lock.json": "{}",
        "electron-builder.yml": RULES,
        "scripts/pack.mjs": "import {build} from 'electron-builder'; build();",
        "src/index.ts": "export const x = 0",
        "tsconfig.json": '{"include":["src/**/*.ts"],"exclude":["tests"]}',
        "tests/data.bin": "data",
        "tests/helpers.ts": "tools",
        TEST: "assert(true)",
        ".gitignore": "release/",
        **overrides,
    }
    for path, content in files.items():
        if content is not None:
            file = root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content, encoding="utf8")
    initialize_snapshot_repository(root)
    return GitWorktreeFactory.revision(root)


def _commit(root, path, text="new"):
    (root / path).write_text(text, encoding="utf8")
    assert git_at(root, "add", "--", path, timeout=10).returncode == 0
    assert git_at(root, "commit", "-m", "update", timeout=10).returncode == 0
    return GitWorktreeFactory.revision(root)


def test_only_isolated_test_entry_changes_carry_hashes_and_preserve_original_build_revision(tmp_path):
    base = _project(tmp_path)
    signature = build_signature(tmp_path, base, PACK)
    assert signature
    outputs = ["release/app.exe", "release/record.json"]
    (tmp_path / "release").mkdir()
    for name in outputs:
        (tmp_path / name).write_text(base)
    receipt = dict(
        argv=PACK,
        outputs=file_fingerprints(tmp_path, outputs),
        input_sha256=signature,
        commit=base,
        exit_code=0,
    )
    middle = _commit(tmp_path, TEST)
    final = _commit(tmp_path, "tests/regression.spec.mjs")
    (proof,) = carry_builds(tmp_path, base, [TEST], [receipt], middle)
    (again,) = carry_builds(tmp_path, middle, ["tests/regression.spec.mjs"], [proof], final)
    assert again["built_at"] == base and again["commit"] == middle
    assert again["outputs"] == receipt["outputs"]
    assert build_signature(tmp_path, final, PACK, ["tests"]) != build_signature(tmp_path, base, PACK, ["tests"])
    assert build_signature(tmp_path, final, ["npm", "test"]) != build_signature(tmp_path, base, ["npm", "test"])
    (tmp_path / outputs[0]).write_text("tampered")
    assert not carry_builds(tmp_path, middle, [TEST], [proof], final)


@pytest.mark.parametrize(
    "changes",
    [
        {"electron-builder.yml": None},
        {"electron-builder.yml": "files:\n  - '**/*'\n"},
        {"electron-builder.yml": RULES + "extraResources:\n  - tests/**/*\n"},
        {"electron-builder.yml": RULES + "extends: ./extra.yml\n"},
        {"electron-builder.yml": RULES + "  - 'tests/**/*'\n"},
        {"tsconfig.json": '{"include":["**/*"]}'},
        {"scripts/pack.mjs": "import '../tests/feature/login.test.ts'"},
        {"scripts/pack.mjs": "import './test.mjs'"},
        {"scripts/pack.mjs": "copy('tests', 'dist/tests')"},
        {"scripts/pack.mjs": "const files = globSync('**/*')"},
        {"src/index.ts": "import '../tests/feature/login.test'"},
        {"src/index.ts": "import.meta.glob('../../**/*')"},
        {"package.json": json.dumps({"scripts": {"dist": "npm test && electron-builder"}})},
        {
            "package.json": json.dumps(
                {"scripts": {"dist": "electron-builder", "predist": "node tests/entry.js"}}
            )
        },
        {"package.json": "invalid"},
    ],
)
def test_ambiguous_or_executed_tests_are_always_material(tmp_path, changes):
    first = _project(tmp_path, **changes)
    latest = _commit(tmp_path, TEST)
    before = build_signature(tmp_path, first, PACK)
    after = build_signature(tmp_path, latest, PACK)
    assert before and after and before != after


@pytest.mark.parametrize("path", ["tests/helpers.ts", "tests/data.bin", "src/index.ts", "package-lock.json"])
def test_fixtures_and_real_product_sources_still_invalidate(tmp_path, path):
    start = _project(tmp_path)
    latest = _commit(tmp_path, path)
    assert build_signature(tmp_path, start, PACK) != build_signature(tmp_path, latest, PACK)


@pytest.mark.parametrize(
    "consumer", [None, "verify", "embedded", "in-script", "declared", "extensionless", "queue"]
)
def test_only_bound_verifiers_outside_the_packaging_chain_can_change_without_rebuilding(tmp_path, consumer):
    script = "scripts/verify.js" if consumer == "extensionless" else "scripts/verify-release.mjs"
    suite = "tests/receiver.mjs"
    scripts = {
        "dist": "node scripts/pack.mjs",
        "verify:release": "node scripts/verify-release.mjs",
        "test": "node scripts/run-tests.mjs",
    }
    changes = {
        script: "console.log('verify')",
        suite: "console.log('tests')",
        "scripts/run-tests.mjs": "import '../tests/receiver.mjs'",
        "tsconfig.json": '{"compilerOptions":{"noEmit":true},"include":["src","tests"]}',
    }
    if consumer == "verify":
        scripts["dist"] += " && npm run verify:release"
    if consumer == "embedded":
        changes["src/index.ts"] = "import '../tests/receiver.mjs'"
    if consumer == "extensionless":
        changes["scripts/pack.mjs"] = (
            "import {createRequire} from 'node:module'; const require=createRequire(import.meta.url); require('./verify');"
        )
        scripts["verify:release"] = "node scripts/verify.js"
    if consumer == "queue":
        changes["scripts/pack.mjs"] = (
            "import {execSync} from 'node:child_process'; const queue=[];\n"
            "queue.push('npm run verify:release');\nfor(const cmd of queue) execSync(cmd);"
        )
    if consumer == "in-script":
        changes["scripts/pack.mjs"] = "import './verify-release.mjs'"
    changes["package.json"] = json.dumps({"scripts": scripts})
    base = _project(tmp_path, **changes)
    inputs = ["tests"] if consumer == "declared" else []
    name = "release/app.zip"
    (tmp_path / "release").mkdir()
    (tmp_path / name).write_text("first")
    receipt = dict(
        argv=PACK,
        outputs=file_fingerprints(tmp_path, [name]),
        input_sha256=build_signature(tmp_path, base, PACK, inputs),
        inputs=inputs,
        commit=base,
        exit_code=0,
    )
    _commit(tmp_path, script)
    current = _commit(tmp_path, suite)
    assert not carry_builds(tmp_path, base, [script, suite], [receipt], current)
    carried = carry_builds(tmp_path, base, [script, suite], [receipt], current, verified_checks={script, suite})
    if consumer:
        assert not carried
    else:
        (proof,) = carried
        assert proof["built_at"] == base and proof["outputs"] == receipt["outputs"]
        assert sorted(proof["verification_only"]) == sorted((script, suite))
        amended = _commit(tmp_path, "src/index.ts", "real product change")
        assert not carry_builds(tmp_path, current, [suite], [proof], amended, verified_checks={script, suite})
        (tmp_path / name).write_text("changed")
        assert not carry_builds(
            tmp_path, base, [script, suite], [receipt], current, verified_checks={script, suite}
        )


def test_verified_lock_marker_survives_docs_not_lock_or_install_marker_changes(tmp_path):
    base = _project(tmp_path, **{"README.md": "first"})
    command = ["npm", "ci"]
    marker = "node_modules/.package-lock.json"
    (tmp_path / "node_modules").mkdir()
    (tmp_path / marker).write_text("installation")
    receipt = dict(
        argv=command,
        outputs=file_fingerprints(tmp_path, [marker]),
        input_sha256=build_signature(tmp_path, base, command),
        commit=base,
        exit_code=0,
    )
    current = _commit(tmp_path, "README.md", "new instructions")
    assert carry_builds(tmp_path, base, ["README.md"], [receipt], current)
    (tmp_path / marker).write_text("different")
    assert not carry_builds(tmp_path, base, ["README.md"], [receipt], current)
    (tmp_path / marker).write_text("installation")
    updated = _commit(tmp_path, "package-lock.json", "new lock")
    assert not carry_builds(tmp_path, current, ["package-lock.json"], [receipt], updated)


def test_unpromised_setup_marker_only_carries_across_irrelevant_changes(tmp_path):
    base = _project(tmp_path, **{"README.md": "old", "tests/suite.mjs": "check"})
    command = ["npm", "ci", "--no-audit", "--no-fund"]
    marker = "node_modules/.package-lock.json"
    (tmp_path / "node_modules").mkdir()
    (tmp_path / marker).write_text("installed")
    receipt = dict(
        argv=command,
        outputs={},
        setup_marker=file_fingerprints(tmp_path, [marker]),
        input_sha256=build_signature(tmp_path, base, command),
        commit=base,
        exit_code=0,
    )
    tip = _commit(tmp_path, "tests/suite.mjs")
    assert not carry_builds(tmp_path, base, ["tests/suite.mjs"], [receipt], tip)
    (saved,) = carry_builds(
        tmp_path, base, ["tests/suite.mjs"], [receipt], tip, verified_checks={"tests/suite.mjs"}
    )
    assert saved["outputs"] == {} and saved["setup_marker"] == receipt["setup_marker"]
    (tmp_path / marker).unlink()
    assert not carry_builds(
        tmp_path, base, ["tests/suite.mjs"], [receipt], tip, verified_checks={"tests/suite.mjs"}
    )


def test_install_lifecycle_hook_cannot_use_stale_setup_proof(tmp_path):
    manifest = json.dumps({"scripts": {"postinstall": "node scripts/setup.mjs"}})
    original = _project(
        tmp_path, **{"package.json": manifest, "README.md": "old", "scripts/setup.mjs": "import './custom.mjs'"}
    )
    command = ["npm", "ci"]
    marker = "node_modules/.package-lock.json"
    (tmp_path / "node_modules").mkdir()
    (tmp_path / marker).write_text("installed")
    receipt = dict(
        argv=command,
        outputs=file_fingerprints(tmp_path, [marker]),
        input_sha256=build_signature(tmp_path, original, command),
        commit=original,
        exit_code=0,
    )
    tip = _commit(tmp_path, "README.md")
    assert not carry_builds(tmp_path, original, ["README.md"], [receipt], tip)


def test_document_referenced_by_indirect_renderer_is_a_build_input(tmp_path):
    # npm run dist -> a differently named renderer -> README.md.
    base = _project(
        tmp_path,
        **{
            "README.md": "original",
            "package.json": json.dumps({"scripts": {"dist": "node scripts/render.mjs"}}),
            "scripts/render.mjs": "import {readFileSync} from 'node:fs'; console.log(readFileSync('README.md'));",
        },
    )
    latest = _commit(tmp_path, "README.md", "updated")
    assert build_signature(tmp_path, base, PACK) != build_signature(tmp_path, latest, PACK)


def test_markdown_mime_types_do_not_make_a_readme_a_packaging_dependency(tmp_path):
    start = _project(
        tmp_path,
        **{
            "README.md": "first",
            "src/mime.ts": "export const types = {\n  '.txt': 'text/plain', '.md': 'text/markdown',\n};",
        },
    )
    current = _commit(tmp_path, "README.md", "new instructions")
    assert build_signature(tmp_path, start, PACK) == build_signature(tmp_path, current, PACK)


def test_a_helper_called_test_can_still_render_a_manual_for_the_packager(tmp_path):
    command = ["python", "pack.py"]
    start = _project(
        tmp_path,
        **{
            "README.md": "first",
            "pack.py": "from test_renderer import manual\nopen('index.html','w').write(manual)",
            "test_renderer.py": "manual = open('README.md').read()",
        },
    )
    current = _commit(tmp_path, "README.md", "new instructions")
    assert build_signature(tmp_path, start, command) != build_signature(tmp_path, current, command)


@pytest.mark.parametrize(
    "consumer",
    [
        {"electron-builder.yml": "files:\n  - '**/*'\n"},
        {"package.json": json.dumps({**PACKAGE, "build": {"files": ["**/*"]}}), "electron-builder.yml": None},
        {"scripts/pack.mjs": "import fs from 'node:fs'; fs.cpSync('.', '../payload', {recursive:true});"},
        {"scripts/pack.mjs": "import {globSync} from 'node:fs'; console.log(globSync('**/*'));"},
    ],
)
def test_broad_package_inclusion_keeps_documents_in_the_build_key(tmp_path, consumer):
    root = _project(tmp_path, **{"README.md": "first", **consumer})
    next_commit = _commit(tmp_path, "README.md", "changed")
    assert build_signature(tmp_path, root, PACK) != build_signature(tmp_path, next_commit, PACK)


def test_legacy_key_cannot_be_reused_when_a_consumed_readme_is_deleted(tmp_path):
    start = _project(
        tmp_path,
        **{
            "README.md": "first",
            "scripts/render.mjs": "import fs from 'node:fs'; if (fs.existsSync('README.md')) console.log(fs.readFileSync('README.md'));",
            "scripts/pack.mjs": "import './render.mjs';",
        },
    )
    assert git_at(tmp_path, "rm", "--", "README.md", timeout=10).returncode == 0
    assert git_at(tmp_path, "commit", "-m", "remove readme", timeout=10).returncode == 0
    current = GitWorktreeFactory.revision(tmp_path)
    # The former scanner missed the renderer and omitted README from this receipt.
    old_key = build_signature(tmp_path, current, PACK)
    assert old_key and old_key != build_signature(tmp_path, start, PACK)
    saved = tmp_path / "release/app.zip"
    saved.parent.mkdir()
    saved.write_bytes(b"contains first")
    receipt = dict(
        argv=PACK,
        outputs=file_fingerprints(tmp_path, ["release/app.zip"]),
        commit=start,
        input_sha256=old_key,
        exit_code=0,
    )
    assert not carry_builds(tmp_path, start, ["README.md"], [receipt], current)
