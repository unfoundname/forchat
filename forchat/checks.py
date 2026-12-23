"""Shared execution of deterministic project checks in a workspace."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from itertools import groupby
from pathlib import Path

from . import subproc
from .atomic_file import native_path
from .automation_media import automated_launch, check_media
from .check_specs import NODE_CHECK_SUFFIXES, input_runner, resolve_check, valid_check_timeout
from .env_scrub import clean_environ
from .node_check_entries import package_directories, parent_runner, private_runner_inputs
from .process_environment import parallel_check_index


def _installed_runner(root, work, entry):
    search = list(package_directories(root, work))
    external = False
    for directory in search:
        path = (directory / "node_modules" / entry).resolve()
        if not path.is_relative_to(search[-1]) or ".worktrees" in path.relative_to(search[-1]).parts:
            external = True
            continue
        if Path(native_path(path)).is_file():
            return str(path)
    if runner := parent_runner(work, entry):
        return str(runner)
    if external:
        raise FileNotFoundError(f"{entry} 的依赖链接指向当前工作树外。请在本树按锁文件安装依赖，勿改动其他工作树。")
    raise FileNotFoundError(f"缺少已安装的 {entry}，请在当前工作树按锁文件安装依赖后重试")


def _check_command(root, target, work, args):
    if private_runner_inputs(target, args) is not None:
        return ["node", str(target), *args]
    if target.name == "package.json" or input_runner(target, work, args):
        if args == ["test"]:
            return [shutil.which("npm") or "npm", "test"]
        if args[0] == "node":
            return args
        if args[0] in ("npm", "pnpm"):
            return [shutil.which(args[0]) or args[0], *args[1:]]
        entry = {"vitest":"vitest/vitest.mjs", "tsc":"typescript/bin/tsc"}[args[0]]
        return ["node", _installed_runner(root, work, entry), *args[1:]]
    if target.suffix not in NODE_CHECK_SUFFIXES:
        return [sys.executable, str(target), *args]
    if target.stem.endswith((".test", ".spec")):
        with Path(native_path(target)).open("rb") as stream:
            header = stream.read(32768)
        if re.search(rb"""(?:\bfrom\s*|\b(?:require|import)\s*\(?\s*)['"]vitest['"]|@vitest-environment\b""", header):
            runner = _installed_runner(root, work, "vitest/vitest.mjs")
            path = target.relative_to(work) if target.is_relative_to(work) else target
            return ["node", runner, "run", path.as_posix(), *args]
    runner = ["node"]
    if target.suffix in {".ts", ".tsx", ".mts", ".cts"}:
        runner.extend(["--import","tsx"])
    if target.stem.endswith(".test"):
        runner.append("--test")
        # Node expands test paths as globs. An absolute glob may require
        # listing private ancestors even when the project itself is accessible.
        if target.is_relative_to(work):
            return [*runner, "./" + target.relative_to(work).as_posix(), *args]
    return [*runner, str(target), *args]


def _matched_node_test(output, command):
    # Node can emit a passing synthetic file test even when a filter ran
    # zero subtests. Never use that file wrapper as an acceptance result.
    files = {Path(name).name for name in command[2:] if not name.startswith("--")}
    for match in re.finditer(r"(?m)^\s*ok \d+ - (.+)$", output):
        label = match[1].strip()
        if Path(label).name not in files and not re.search(r" # (SKIP|TODO)\b", label, re.I):
            return True
    return False


def _run_one(item, root, trusted, timeout, *, index=None):
    subproc.check_cancelled()
    started = time.monotonic()
    script = str(item.get("script") or "")
    target, work, args, problem = resolve_check(root, item, trusted)
    timeout = item.get("timeout_seconds", timeout)
    if not valid_check_timeout(timeout):
        problem = "timeout_seconds 必须为有限的正数"
    row = {
        "name": str(item.get("name") or script or "?"),
        "status": "fail", "script": str(target), "returncode": None,
        "stdout": "", "stderr": "", "error": problem,
    }
    if not problem:
        token = parallel_check_index.set(index)
        try:
            command = _check_command(root, target, work, [str(a) for a in args])
            filtered = command[:2] == ["node", "--test"] and any(
                value.startswith("--test-name-pattern=") for value in command[2:])
            if filtered:
                command.insert(2, "--test-reporter=tap")
            physical = check_media(row["name"],root,target,work,command)
            row["media_mode"]="physical" if physical else "synthetic"
            with automated_launch(physical=physical):
                proc = subproc.run(command, cwd=work, timeout=float(timeout), env=clean_environ())
        except subprocess.TimeoutExpired:
            row["error"] = f"超时 >{timeout}s"
        except subproc.SandboxUnavailable as exc:
            row["error"] = f"沙箱不可用：{exc}"
        except (OSError, ValueError) as exc:
            row["error"] = f"无法执行检查：{exc}"
        else:
            row.update(status="pass" if proc.returncode == 0 else "fail",
                       returncode=proc.returncode, stdout=proc.stdout or "",
                       stderr=proc.stderr or "")
            if filtered and not proc.returncode and not _matched_node_test(row["stdout"], command):
                row.update(status="fail", error="测试名称未匹配到实际通过的用例，请核对模式或执行完整测试文件")
        finally:
            parallel_check_index.reset(token)
    row["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return row


def run_python_checks(
    checks: list[dict],
    workspace: Path | str,
    timeout_seconds: float,
    trusted_root: Path | str | None = None,
) -> dict:
    """Run checks in workspace; trusted_root only adds host-owned script paths.

    The trusted root never expands the allowed working directory. A nonempty
    error identifies a boundary or execution failure rather than a failing check.
    """
    root = Path(workspace).resolve()
    trusted = Path(trusted_root).resolve() if trusted_root is not None else None
    results: list[dict] = []
    ordered = enumerate((item if isinstance(item, dict) else {} for item in checks), 1)
    for parallel, group in groupby(ordered, lambda pair: pair[1].get("parallel") is True):
        items = list(group)
        if not parallel or len(items) == 1:
            results.extend(_run_one(item, root, trusted, timeout_seconds) for _, item in items)
            continue
        # Preserve worker cancellation and process policy, and keep declaration
        # order stable even when a later check finishes first.
        with ThreadPoolExecutor(max_workers=min(len(items), 4), thread_name_prefix="forchat-check") as pool:
            jobs = [pool.submit(copy_context().run, _run_one, item, root, trusted, timeout_seconds, index=i)
                    for i, item in items]
            results.extend(job.result() for job in jobs)
    status = "pass" if results and all(r["status"] == "pass" for r in results) else "fail"
    return {"status": status, "checks": results}
