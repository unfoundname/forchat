"""Carry host-observed build outputs across verified integration changes."""

import hashlib
import json
import re
from functools import cache
from pathlib import Path
from subprocess import SubprocessError

from ...check_evidence import file_fingerprints
from ...command_result import delivery_succeeded
from ...node_check_entries import locked_install
from ...worktree import git_at
from .node_build_inputs import (
    isolated_package_tests,
    isolated_test_path,
    plain_install,
    verifier_entry,
)
from .node_release_payload import payload_transition
from .release_notes import readme_file


def documentation(path):
    name = Path(path)
    return readme_file(path) or (
        len(name.parts) > 1
        and name.parts[0].casefold() == "docs"
        and name.suffix.casefold() in {".md", ".markdown"}
    )


def _document_consumer(root, revision, argv, paths, isolated):
    # Manuals embedded by a build are inputs even when not explicitly listed.
    if any(documentation(arg) for arg in argv):
        return True
    # The executable in argv can be a package manager or a thin wrapper.
    # Inspect the whole snapshot, including helpers and runtime imports, not
    # just files whose names happen to contain "build" or "pack".
    entries = [".", ":(exclude,icase)*.md", ":(exclude,icase)*.markdown", ":(exclude,icase)README"]
    result = git_at(
        root,
        "grep",
        "--no-textconv",
        "-I",
        "-i",
        "--no-color",
        "--no-line-number",
        "--no-heading",
        "-E",
        r"""readme([.](md|markdown)|['"]|$)|docs[/\\]|['"]docs['"]|[*.][.]md([^a-z]|$)|['"][.]md['"]|"""
        r"""['"]([.]/)?[*][*]/[*]['"]|(cpSync|cp|copySync|copytree|glob|globSync) *\( *['"][.](/)?['"]""",
        revision,
        "--",
        *entries,
        timeout=12,
    )
    if result.returncode:
        return result.returncode != 1
    # This whole YAML list entry excludes Markdown. Any positive reference,
    # ambiguous expression or matching executable script still counts as input.
    exclusion = re.compile(re.escape(revision) + r""":electron-builder\.ya?ml:\s*-\s*(['"])!\*\*/\*\.md\1\s*""")
    rows = result.stdout.splitlines()
    if not rows:
        return True
    standalone = None
    # A literal file-type lookup is not a request to include all matching files.
    mime_entries = re.compile(r"""\s*(?:['"]\.\w+['"]\s*:\s*['"][\w.+-]+/[\w.+-]+['"]\s*,\s*)+""")
    for row in rows:
        if exclusion.fullmatch(row):
            continue
        file, sep, line = row.removeprefix(revision + ":").partition(":")
        if not sep or file not in paths:
            return True
        if mime_entries.fullmatch(line):
            continue
        if file.startswith("tests/") and isolated(True):
            continue
        if (
            len(argv) == 2
            and argv[0] == "python"
            and Path(file).match("test_*.py")
            and Path(argv[1]).as_posix() != file
        ):
            if standalone is None:
                # A test module may double as an imported renderer or be
                # discovered by a wrapper. Inspect helpers in the same revision.
                scan = git_at(
                    root,
                    "grep",
                    "-qiE",
                    "--no-textconv",
                    r"test_|pytest|unittest|importlib|__import__|subprocess|glob|listdir|iterdir|walk\(",
                    revision,
                    "--",
                    "*.py",
                    timeout=12,
                )
                standalone = scan.returncode == 1
            if standalone:
                continue
        return True
    return False


def build_signature(root, revision, argv, inputs=(), *, verified_checks=()):
    """Hash Git object identities, file modes and names, never mtimes or the HEAD label."""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        return None
    try:
        tree = git_at(root, "ls-tree", "-rz", "--full-tree", revision, timeout=18)
        if tree.returncode or not tree.stdout.endswith("\0") or "\ufffd" in tree.stdout:
            return None
        digest = hashlib.sha256(json.dumps([argv, inputs], ensure_ascii=False).encode("utf8"))
        matched = set()
        docs = None
        rows = tree.stdout[:-1].split("\0")
        paths = {r.partition("\t")[2] for r in rows}

        @cache
        def isolated(javascript_only):
            return isolated_package_tests(root, revision, argv, paths, javascript_only=javascript_only)

        for row in rows:
            meta, sep, path = row.partition("\t")
            if not sep or not meta.startswith(("100644 blob ", "100755 blob ")):
                return None
            selected = {p for p in inputs if path == p or path.startswith(p + "/")}
            matched.update(selected)
            # A Worker may add tracked documentation, never exclude the rest of the tree.
            if not selected and documentation(path):
                if docs is None:
                    docs = _document_consumer(root, revision, argv, paths, isolated)
                if not docs:
                    continue
            if not selected and verifier_entry(path, verified_checks) and isolated(True):
                continue
            if not selected and isolated_test_path(path) and isolated(False):
                continue
            digest.update(b"\0" + row.encode("utf-8"))
        return digest.hexdigest() if matched == set(inputs) else None
    except (OSError, RuntimeError, ValueError, SubprocessError):
        return None


def same_declaration(receipt, entry):
    return (
        tuple(receipt["argv"]) == entry.argv
        and tuple(receipt.get("inputs", ())) == entry.inputs
        and set(receipt.get("declared_outputs", receipt.get("outputs", {}))) == set(entry.outputs)
    )


def retained_proof(receipt, previous, signature, files):
    """Validate a transition using the original input signature and all on-disk digests."""
    if (
        not signature
        or signature != receipt.get("input_sha256")
        or not files
        or files != (receipt.get("outputs") or receipt.get("setup_marker"))
        or not delivery_succeeded(receipt)
        or (locked_install(receipt["argv"]) and not all(f.startswith("node_modules/") for f in files))
    ):
        return None
    return {**receipt, "commit": previous, "built_at": receipt.get("built_at", previous)}


def carry_builds(checkout, previous, changed, receipts, target, *, verified_checks=()):
    entries = {p for p in verified_checks if verifier_entry(p, verified_checks)}
    if any(not (documentation(path) or isolated_test_path(path) or path in entries) for path in changed):
        return []
    retained = []
    for receipt in receipts:
        if not receipt or not receipt.get("input_sha256"):
            continue
        outputs = receipt.get("outputs") or receipt.get("setup_marker")
        if (
            not outputs
            or locked_install(receipt["argv"])
            and not plain_install(checkout, target, receipt["argv"])
        ):
            continue
        inputs = receipt.get("inputs", ())
        # Recheck the original commit even if the target matches a legacy
        # receipt. An older scanner may have overlooked a now deleted input.
        source = receipt.get("built_at") or receipt.get("commit")
        if not source:
            continue
        signature = build_signature(checkout, source, receipt["argv"], inputs)
        if not signature or signature != receipt["input_sha256"]:
            continue
        current = build_signature(checkout, target, receipt["argv"], inputs)
        if not current:
            continue
        if current != signature and payload_transition(checkout, receipt, source, target, verified_checks):
            # Only carry a candidate. This proof must not authorize signing or
            # bypass the clean build and explicit verification command.
            receipt = {**receipt, "verify_payload": True}
        elif current != signature:
            # Checks may have been bound after the first build. Apply the same
            # production boundary to both complete snapshots, never just a diff.
            if not entries:
                continue
            before = build_signature(checkout, source, receipt["argv"], inputs, verified_checks=entries)
            if not before or before != build_signature(
                checkout, target, receipt["argv"], inputs, verified_checks=entries
            ):
                continue
            receipt = {**receipt, "verification_only": sorted(entries), "production_sha256": before}
        files = file_fingerprints(checkout, list(outputs))
        if proof := retained_proof(receipt, previous, signature, files):
            retained.append(proof)
    return retained
