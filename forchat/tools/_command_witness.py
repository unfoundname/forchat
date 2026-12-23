"""Collect scoped observations alongside the shell's own exit and output."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from uuid import uuid4

from ..atomic_file import open_resolved_file, read_regular_file
from ..check_specs import relative_check_path
from ..command_result import record_command_observations
from ..input_snapshot import output_tree
from ..isolation import ProjectIsolation, current, workspace
from ..secrets_runtime import redact_secrets
from ..text import clip_text

DIAGNOSTIC = re.compile(r"\berror TS\d+\b|\berror[: ]|\bfatal\b|could not resolve|^\s*(?:FAIL\b|✖|not ok\b)", re.I)
_SOURCE_LOCATION = re.compile(
    r"(?P<path>(?:[A-Za-z]:[/\\])?[^:\r\n]{1,350}?\.[A-Za-z][A-Za-z0-9]{0,14})"
    r"(?::[1-9]\d*(?::[1-9]\d*)?|\([1-9]\d*,\s*[1-9]\d*\)):",
)


def first_command_diagnostic(*streams: str) -> tuple[str, re.Match[str] | None]:
    """Prefer an actionable source location to a generic compiler error heading."""
    first = ""
    for stream in streams:
        for line in stream.splitlines():
            line = line.strip()
            if not DIAGNOSTIC.search(line):
                continue
            if location := _SOURCE_LOCATION.match(line):
                return line, location
            first = first or line
    return first, None


def _file_state(root: Path, name: str) -> dict:
    path = root / name

    def resolve():
        return path if path.resolve() == path and path.is_file() and path.stat().st_nlink == 1 else None

    try:
        if not path.exists() and path.resolve() == path:
            return {"state": "missing"}
        if path.is_dir():
            files = output_tree(root, name)
            return {"state": "directory", "files": files, "count": len(files)}
        with open_resolved_file(resolve) as (_, stream, info):
            digest = hashlib.sha256()
            remaining = info.st_size
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    return {"state": "unverified"}
                digest.update(chunk)
                remaining -= len(chunk)
            final = os.fstat(stream.fileno())
            if ((info.st_mtime_ns, info.st_size) == (final.st_mtime_ns, final.st_size)
                    and resolve() and os.path.samestat(final, path.stat())):
                return {"state": "file", "bytes": info.st_size, "mtime_ns": info.st_mtime_ns,
                        "sha256": digest.hexdigest()}
    except (OSError, ValueError, RuntimeError):
        pass
    return {"state": "unverified"}


class CommandWitness:
    def __init__(self, cwd: Path, paths, capture_native: bool, *, filtered: bool = False):
        if paths is not None and (not isinstance(paths, list) or
                                  not all(relative_check_path(p) and (cwd / p).resolve().is_relative_to(workspace().resolve())
                                          for p in paths)):
            raise ValueError("observe_outputs 需要工作区内相对于 cwd 的文件或目录路径")
        self.cwd = cwd
        self.before = {p: _file_state(cwd, p) for p in paths or []}
        self.active = bool(capture_native or paths)
        self.filtered = filtered
        self.temp = None
        policy = current()
        if capture_native and isinstance(policy, ProjectIsolation) and policy.filesystem != "read_only":
            folder = workspace().resolve() / ".forchat-sandbox-tmp"
            if folder.resolve() != folder:
                raise ValueError("命令取证目录不能经过链接")
            folder.mkdir(exist_ok=True)
            self.temp = folder / ("evidence-" + uuid4().hex)
            self.temp.mkdir()  # Inherit the project ACL, including its AppContainer.

    def finish(self, *, exit_code=None, stdout="", stderr="", status="returned", earlier_exits=None):
        observations = []
        transcript: dict = {}
        try:
            if self.temp:
                directory = self.temp
                if directory.resolve() == directory:
                    for entry in sorted(directory.glob("*.json"))[:32]:
                        try:
                            raw = read_regular_file(entry, 48000)
                            record = json.loads(raw) if raw else {}
                            if isinstance(record, dict) and type(record.get("exit")) is int:
                                observations.append({"source": "node", "exit": record["exit"], **{
                                    key: record[key][:1200] for key in ("program", "diagnostic", "first")
                                    if isinstance(record.get(key), str)}})
                                samples = {key: redact_secrets(record[key][:4096]) for key in ("stdout", "stderr")
                                           if isinstance(record.get(key), str)}
                                if samples:
                                    transcript[entry.stem] = {"program": redact_secrets(str(record.get("program", ""))[:200]),
                                                              **samples}
                        except (OSError, ValueError):
                            continue
            for name, before in self.before.items():
                after = _file_state(self.cwd, name)
                states = before["state"], after["state"]
                if states == ("directory", "directory"):
                    change = "same_bytes" if before["files"] == after["files"] else "changed_bytes"
                elif states == ("file", "file"):
                    change = "same_bytes" if before["sha256"] == after["sha256"] else "changed_bytes"
                else:
                    change = {("missing", "file"): "created", ("file", "missing"): "removed",
                              ("missing", "directory"): "created", ("directory", "missing"): "removed",
                              ("missing", "missing"): "still_missing"}.get(states, "unverified")
                observations.append({"path": name, "before": before, "after": after, "change": change})
            if self.active and (observations or self.filtered or exit_code or status != "returned"):
                receipt = {"source": "command", "status": status, "outer_exit": exit_code}
                if earlier_exits:
                    receipt["earlier_exits"] = earlier_exits
                for label, output in (("stdout", stdout), ("stderr", stderr)):
                    if isinstance(output, bytes):
                        output = output.decode("utf-8", errors="replace")
                    lines = (output or "").splitlines()
                    if output:
                        transcript[label] = clip_text(redact_secrets(output), 64 * 1024, label)
                    receipt[label + "_lines"] = len(lines)
                    receipt[label + "_first"] = next((line[:800] for line in lines if line.strip()), "")
                    receipt[label + "_diagnostic"] = first_command_diagnostic(output or "")[0][:1200]
                observations.append(receipt)
        finally:
            if self.temp and self.temp.resolve() == self.temp:
                shutil.rmtree(self.temp, ignore_errors=True)
        if not observations:
            return ""
        safe = [{key: redact_secrets(value) if isinstance(value, str) else value
                 for key, value in entry.items()} for entry in observations]
        record_command_observations(safe, transcript)
        display = [{key: {k: v for k, v in value.items() if k != "files"}
                    if isinstance(value, dict) and value.get("state") == "directory" else value
                    for key, value in row.items()} for row in safe]
        return "\n@@COMMAND_OBSERVATIONS " + json.dumps(display, ensure_ascii=False)
