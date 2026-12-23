"""Check an unsigned release manifest against a new build before reusing package bytes."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from ...atomic_file import (
    ordinary_project_directory,
    ordinary_project_file,
    read_regular_file,
    write_atomic_bytes,
)
from ...check_evidence import file_fingerprints, unique_keys
from ...worktree import git_at, tracked_changes
from .node_build_inputs import isolated_test_path, payload_scripts


def _git(root, *args):
    row = git_at(root, *args, timeout=15)
    if row.returncode:
        raise ValueError("无法读取构建提交")
    return row.stdout.strip()


def payload_transition(root, receipt, source, target, checks):
    """A hint, never a successful build proof. Rechecked at command execution."""
    if (tuple(receipt["argv"]) != ("npm", "run", "release") or receipt.get("inputs")
            or not checks or not receipt.get("outputs") or not source or source == target):
        return False
    if not any(Path(f).name == "release-record.json" for f in receipt["outputs"]):
        return False
    changed = _git(root, "diff", "--no-renames", "--name-only", "-z", source, target, "--").rstrip("\0")
    return bool(changed) and all(p in checks and isolated_test_path(p) for p in changed.split("\0"))


def _dist_files(root):
    result = set()
    queue = [Path("dist")]
    while queue:
        part = queue.pop()
        folder = ordinary_project_directory(root, part)
        if not folder:
            raise ValueError("构建目录不是项目普通目录")
        with os.scandir(folder) as children:
            for entry in children:
                item = part / entry.name
                if entry.is_dir(follow_symlinks=False):
                    queue.append(item)
                elif ordinary_project_file(root, item):
                    result.add(item.as_posix())
                else:
                    raise ValueError("构建目录中有非普通文件")
    return result


def _check_files(root, files):
    expected = {}
    for name, info in files.items():
        path = ordinary_project_file(root, Path(name))
        if not path or type(info["size"]) is not int or path.stat().st_size != info["size"]:
            raise ValueError("构建载荷大小不匹配")
        expected[name] = info["sha256"]
    if not expected or file_fingerprints(root, list(expected)) != expected:
        raise ValueError("构建载荷摘要不匹配")
    return expected


def _verify_build(root, document):
    app = document["build"]["appFiles"]
    if set(app) != _dist_files(root):
        raise ValueError("构建文件清单已变化")
    _check_files(root, {"package-lock.json": document["toolchain"]["lock"]})
    return _check_files(root, app)


@dataclass(frozen=True)
class PayloadRecord:
    name: str
    old: bytes
    updated: bytes
    head: str

    @classmethod
    def prepare(cls, root, original, target, build_outputs, checks):
        source = original["built_at"]
        if not payload_transition(root, original, source, target, checks) or not payload_scripts(root, target):
            raise ValueError("需要重新打包")
        outputs = original["outputs"]
        name, = [n for n in outputs if Path(n).name == "release-record.json"]
        manifest = Path(name)
        if _git(root, "--literal-pathspecs", "ls-files", "--", name):
            raise ValueError("不可改写受版本控制的发布记录")
        path = ordinary_project_file(root, manifest)
        raw = read_regular_file(path, 2_000_000) if path else None
        if not raw or hashlib.sha256(raw).hexdigest() != outputs[name]:
            raise ValueError("记录版本不符")
        data = json.loads(raw, object_pairs_hook=unique_keys)
        prior = original.get("record_at") or source
        if (data["signed"] is not False or data["format"] != 1 or not data["builtAt"]
                or data["commit"] != prior or data["tree"] != _git(root, "rev-parse", prior+"^{tree}")
                or set(data) - {"format", "signed", "commit", "tree", "builtAt", "build", "builtFrom",
                                "product", "platform", "version", "artifacts", "toolchain"}):
            raise ValueError("需要项目重新签发记录")
        app = data["build"]["appFiles"]
        current = _verify_build(root, data)
        if not build_outputs or not build_outputs.items() <= current.items():
            raise ValueError("新构建回执不能证明相同的载荷")
        artifacts = {}
        for item in data["artifacts"].values():
            if not item["name"] or Path(item["name"]).name != item["name"] or item["payload"]["appFiles"] != app:
                raise ValueError("包内载荷声明不符")
            artifacts[manifest.with_name(item["name"]).as_posix()] = item
        if len(artifacts) != len(data["artifacts"]) or set(artifacts) != set(outputs) - {name}:
            raise ValueError("发布产物范围已变化")
        if not _check_files(root, artifacts).items() <= outputs.items():
            raise ValueError("原包摘要已变")
        origin = data.setdefault("builtFrom", {"commit": source, "tree": data["tree"], "recordSha256": outputs[name]})
        if origin["commit"] != source or origin["tree"] != _git(root, "rev-parse", source+"^{tree}"):
            raise ValueError("原构建提交不符")
        data.update(commit=target, tree=_git(root, "rev-parse", target+"^{tree}"))
        updated = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode("utf8")
        return cls(name, raw, updated, target)

    def swap(self, root, *, undo=False):
        before, after = (self.updated, self.old) if undo else (self.old, self.updated)
        def unchanged(_):
            path = ordinary_project_file(root, Path(self.name))
            if not path or read_regular_file(path, 2_000_000) != before:
                raise ValueError("记录在验包期间有其他写入")
        if not undo:
            if _git(root, "rev-parse", "HEAD") != self.head or tracked_changes(root) != []:
                raise ValueError("工作区已经变化")
            _verify_build(root, json.loads(self.updated))
        unchanged(None)
        write_atomic_bytes(root/self.name, after, before_replace=unchanged)

    def is_staged(self, root):
        try:
            path = ordinary_project_file(root, Path(self.name))
            return path is not None and read_regular_file(path, 2_000_000) == self.updated
        except (OSError, ValueError):
            return False

    def rollback(self, root):
        if self.is_staged(root):
            self.swap(root, undo=True)

    def verify(self, root, revision):
        if revision != self.head or not self.is_staged(root):
            raise ValueError("验包期间发布记录发生变化")
        _verify_build(root, json.loads(self.updated))
