"""Host-owned dependency cache admission for a frozen Heavy package."""
import hashlib
import os
from subprocess import SubprocessError

from .app_paths import app_data_dir
from .isolation import ProjectIsolation, bound_workspace, current, host_paths_allowed
from .node_check_environment import MANAGED_NODE_TOOLCHAIN
from .worktree import git_at


_FILES = ("package.json", "pnpm-lock.yaml")
# Change when the accepted registry/lock policy or the published layout changes.
_CACHE_POLICY = b"heavy-frozen-node-v1:win-x64:private-registry-only:ignore-scripts:hoisted-copy"


def host_dependency_cache(root):
    if os.name == "nt":
        cache = app_data_dir() / "cache" / "node-environments"
        if _independent_cache(cache, root):
            return cache
    return None


def _independent_cache(cache, *workspaces):
    try:
        return (cache.is_absolute() and cache.resolve() == cache
                and not any(root.is_relative_to(cache) or cache.is_relative_to(root)
                            for root in (path.resolve() for path in workspaces)))
    except OSError:
        return False


def _committed_inputs(tree, workspace, inputs):
    if not tree.is_relative_to(workspace):
        return False
    # Ignore a repository above the host-bound workspace, even if Git would find it.
    checkout = next((path for path in (tree, *tree.parents)
                     if path.is_relative_to(workspace) and (path / ".git").exists()), None)
    if checkout is None:
        return False
    names = [(tree / name).relative_to(checkout).as_posix() for name in _FILES]
    try:
        result = git_at(checkout, "--literal-pathspecs", "ls-tree", "-z", "HEAD", "--", *names,
                        timeout=5)
        if result.returncode:
            return False
        entries = {}
        for line in filter(None, result.stdout.split("\0")):
            metadata, path = line.split("\t", 1)
            entries[path] = metadata
        if set(entries) != set(names):
            return False
        for name, data in zip(names, inputs):
            mode, kind, revision = entries[name].split()
            if kind != "blob" or mode not in {"100644", "100755"} or len(revision) not in (40, 64):
                return False
            algorithm = "sha1" if len(revision) == 40 else "sha256"
            digest = hashlib.new(algorithm, f"blob {len(data)}\0".encode("ascii"), usedforsecurity=False)
            digest.update(data)
            if digest.hexdigest() != revision:
                return False
        return True
    except (OSError, RuntimeError, ValueError, SubprocessError):
        return False


def frozen_dependency_entry(cache, tree, inputs, *, frozen_archive, toolchain):
    policy = current()
    workspace = bound_workspace()
    if (cache is None or not inputs[1] or toolchain is not None or workspace is None
            or os.name != "nt" or os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() != "AMD64"
            or not isinstance(policy, ProjectIsolation) or host_paths_allowed()
            or policy.env != "clean" or policy.filesystem != "workspace" or policy.process == "none"
            or policy.read_roots or policy.write_roots or not _independent_cache(cache, tree, workspace)):
        return None
    if not frozen_archive and not _committed_inputs(tree, workspace, inputs):
        return None
    key = hashlib.sha256(b"\0".join((_CACHE_POLICY, MANAGED_NODE_TOOLCHAIN.encode("ascii"),
                                    *(hashlib.sha256(data).digest() for data in inputs)))).hexdigest()
    entry = cache / key
    if not _independent_cache(entry, tree, workspace):
        return None
    guard = entry / "execution.lock"
    try:
        info = guard.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return None
    else:
        if not guard.is_file() or getattr(info, "st_reparse_tag", 0) or info.st_nlink != 1:
            return None
    return entry
