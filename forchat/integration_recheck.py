"""Recheck an integration revision using its original backend coordinator and owners.

python -m forchat.integration_recheck PROJECT REVISION SOURCE_RUN OUTPUT [--scaffold-ref REV]
"""
import argparse
import json
from pathlib import Path
import shutil
import sys

from .node_check_environment import prepare_windows_pnpm
from .worktree import GitWorktree, GitWorktreeFactory, git_at


SCAFFOLD = ("package.json", "pnpm-lock.yaml", "tsconfig.json", "tsconfig.main.json",
            "vitest.config.ts", "scripts/vitest.setup.ts")


def tracked(root):
    proc = git_at(root, "ls-files", "-z", timeout=30)
    if proc.returncode:
        raise RuntimeError(proc.stderr)
    return sorted(filter(None, proc.stdout.split("\0")))


def stage(project, ref, output, scaffold):
    commit = GitWorktreeFactory.revision(project, ref)
    output.mkdir(parents=True, exist_ok=False)
    boundary = output / "workspace"
    tree = GitWorktree.create(project, boundary / "candidate", commit).path
    restored = []
    for name in SCAFFOLD:
        if (tree / name).is_file() or not scaffold:
            continue
        source = GitWorktreeFactory.revision(project, scaffold)
        ls = git_at(project, "ls-tree", source, "--", name, timeout=30)
        if not ls.stdout.startswith("100644 blob "):
            continue
        proc = git_at(tree, "restore", "--source", source, "--worktree", "--", name, timeout=30)
        if proc.returncode:
            raise RuntimeError(proc.stderr)
        restored.append(name)
    metadata = {"project": str(project), "revision": ref, "commit": commit, "scaffold": restored}
    (output / "candidate.json").write_text(json.dumps(metadata, indent=2), "utf8")
    prepare_windows_pnpm(tree, output / "install")
    return boundary, tree, tracked(tree) + restored


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("revision")
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--scaffold-ref")
    parser.add_argument("--reconcile-only", action="store_true")
    parser.add_argument("--exclusions", type=Path, help="JSON array of owner/head/target/reason decisions")
    args = parser.parse_args(argv)
    from .integration_ledger import inspect_team, write_ledger
    exclusions = json.loads(args.exclusions.read_text("utf8")) if args.exclusions else []
    if not isinstance(exclusions, list) or not all(isinstance(i, dict) for i in exclusions):
        parser.error("--exclusions requires an array of decision objects")
    if args.output.exists():
        parser.error("use a fresh output directory")
    ledger = inspect_team(args.project.resolve(), args.revision, args.run.resolve(), exclusions)
    if args.reconcile_only or not ledger["ready"]:
        write_ledger(args.output, ledger)
        print(args.output / "slice-reconciliation.json")
        return 0 if ledger["ready"] else 2
    boundary, tree, files = stage(args.project.resolve(), ledger["target"], args.output.resolve(), args.scaffold_ref)
    write_ledger(args.output, ledger)
    from .integration_workers import recheck
    return recheck(args.run.resolve(), args.output.resolve(), boundary, tree, files)


if __name__ == "__main__":
    sys.exit(main())
