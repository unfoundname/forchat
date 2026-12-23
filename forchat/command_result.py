"""Read the native exit status for the exact command that produced a shell receipt."""
from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TypeGuard

from .atomic_file import read_regular_file
from .check_evidence import integration_observations
from .secrets_runtime import redact_secrets

_observer: ContextVar[Callable | None] = ContextVar("forchat_command_observer", default=None)
_accepted_command: ContextVar[AcceptedPackageCommand | None] = ContextVar("forchat_accepted_command", default=None)
_command_execution: ContextVar[dict | None] = ContextVar("forchat_command_execution", default=None)
_environment_blocker: ContextVar[dict | None] = ContextVar("forchat_environment_blocker", default=None)
WORKBENCH_PACKAGE_BINDING = "workbench-installed-project.json"
WORKBENCH_VERIFY_COMMAND = ("forchat", "verify-workbench-package")
_MANIFEST_LIMIT = 8 * 1024**2
_DIGEST = re.compile(r"[a-f0-9]{64}")


class EnvironmentPrerequisite(ValueError):
    """The managed command could not reach its executable phase."""

    def __init__(self, tool: str, reason: str, message: str, *, inputs_sha256: str = ""):
        super().__init__(message)
        self.tool = tool
        self.reason = reason
        self.inputs_sha256 = inputs_sha256


def environment_tool(name: str) -> str | None:
    name = name.lower().removesuffix(".exe").removesuffix(".cmd")
    if name in {"python", "python3", "py"}:
        return "python"
    return name if name in {"node", "pnpm", "npm", "npx"} else None


def record_check_observations(rows, checks):
    execution = _environment_blocker.get()
    if execution is None:
        return
    items = []
    for row, check in zip(rows, checks, strict=True):
        item = {"name": row["name"], "exit_code": row["returncode"], "status": row["status"],
                "elapsed_ms": row.get("elapsed_ms")}
        if row.get("error"):
            item["error"] = redact_secrets(row["error"])[:420]
        elif isinstance(check, dict):
            targets = check.get("covers") or [row["name"]]
            if isinstance(targets, list) and (observed := integration_observations(row, targets)):
                item["integration"] = observed
        items.append(item)
    execution["check_items"] = items


def environment_preflight_enabled() -> bool:
    return _environment_blocker.get() is not None


def record_environment_blocker(tool: str, cwd: Path, reason: str, detail: str = "", *,
                               inputs_sha256: str = "") -> str:
    evidence = _environment_blocker.get()
    if evidence is None:
        return ""
    blocker = {"tool": tool, "cwd": str(cwd), "reason": reason}
    if detail:
        blocker["detail"] = redact_secrets(detail)[:500]
    if inputs_sha256 and _DIGEST.fullmatch(inputs_sha256):
        blocker["inputs_sha256"] = inputs_sha256
    evidence["environment_blocker"] = blocker
    return "。请交给环境负责人（owner:environment）核对；等目标工作树的工具或受管依赖就绪再重试"


@contextmanager
def observe_environment_blockers(log, worker, call_event, *, expected_negative=False):
    evidence: dict = {}
    token = _environment_blocker.set(None if expected_negative else evidence)
    try:
        yield evidence
    finally:
        _environment_blocker.reset(token)
        if blocker := evidence.get("environment_blocker"):
            fields = {key: blocker[key] for key in ("detail", "inputs_sha256") if key in blocker}
            log.append("command_environment_blocked", worker_id=worker.id, delivery=worker.delivery,
                       tool=call_event.get("tool"), tool_call_id=call_event.get("tool_call_id"),
                       call_ts=call_event["ts"], missing_tool=blocker["tool"],
                       cwd=redact_secrets(blocker["cwd"]), reason=blocker["reason"], **fields)


@dataclass(frozen=True)
class AcceptedPackageCommand:
    """The host's admitted package call, separate from model-supplied arguments."""

    owner: str
    checkout: Path
    source_commit: str
    argv: tuple[str, ...]
    inputs: tuple[tuple[str, str], ...]
    outputs: tuple[str, ...]
    build_outputs: tuple[tuple[str, str], ...]
    build_receipt_sha256: str
    case: str = "package"
    build_source_commit: str | None = None
    portable_source_commit: str | None = None
    portable_outputs: tuple[tuple[str, str], ...] = ()
    package_call: tuple[str, int, float] | None = None

    def journal(self) -> dict:
        argv = json.dumps(self.argv, ensure_ascii=False, separators=(",", ":"))
        return {"owner": self.owner, "case": self.case, "source_commit": self.source_commit,
                "checkout": redact_secrets(str(self.checkout)), "command_sha256": sha256(argv.encode()).hexdigest(),
                "inputs": {redact_secrets(path): digest for path, digest in self.inputs},
                "outputs": [redact_secrets(path) for path in self.outputs],
                "build_outputs": {redact_secrets(path): digest for path, digest in self.build_outputs},
                "build_receipt_sha256": self.build_receipt_sha256,
                "build_source_commit": self.build_source_commit, "portable_source_commit": self.portable_source_commit,
                "portable_outputs": {redact_secrets(path): digest for path, digest in self.portable_outputs}}


def current_accepted_package(case: str = "package") -> AcceptedPackageCommand | None:
    accepted = _accepted_command.get()
    return accepted if accepted and accepted.case == case else None


def _installer_manifest_name(digest: str) -> str:
    return f"workbench-installation-{digest}.json"


def record_inspected_installer(output: str, installer_sha256: str, frozen: dict) -> None:
    accepted = current_accepted_package()
    execution = _command_execution.get()
    if (not accepted or accepted.owner != "owner:build" or execution is None or accepted.outputs != (output,)
            or not _DIGEST.fullmatch(installer_sha256)):
        raise ValueError("安装器核验与本轮宿主签收命令不匹配")
    files, renderer = frozen["payload"], frozen["renderer_entry"]
    if any(redact_secrets(name) != name for name in (output, renderer, *files)):
        raise ValueError("安装文件路径含受保护的凭据内容，无法导出清单")
    manifest = {"source_commit": accepted.source_commit, "installer_sha256": installer_sha256,
                "installer_output": output, "renderer_entry": renderer, "payload": files}
    data = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    execution["installer_manifest"] = execution["publish_manifest"](data)
    execution["inspected"] = {output: installer_sha256}


def read_workbench_installation_manifest(run: Path, observation: dict) -> dict:
    """Read the exact manifest bytes from the corresponding host command event."""
    reference = observation.get("installer_manifest")
    digest = reference.get("sha256") if isinstance(reference, dict) else None
    if not isinstance(reference, dict) or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("Workbench 安装文件清单缺少宿主摘要")
    relative = f"artifacts/{_installer_manifest_name(digest)}"
    path = run.resolve() / relative
    if reference.get("path") != relative or path.resolve() != path:
        raise ValueError("Workbench 安装文件清单路径无效")
    data = read_regular_file(path, _MANIFEST_LIMIT)
    if not data or sha256(data).hexdigest() != digest:
        raise ValueError("Workbench 安装文件清单字节与宿主摘要不匹配")
    manifest = json.loads(data)
    accepted = observation.get("accepted_command", {})
    output = manifest.get("installer_output") if isinstance(manifest, dict) else None
    if (not isinstance(manifest, dict) or set(manifest) != {
            "source_commit", "installer_sha256", "installer_output", "renderer_entry", "payload"}
            or not isinstance(output, str) or not isinstance(accepted, dict)
            or observation.get("type") != "command_observations" or accepted.get("case") != "package"
            or accepted.get("owner") != "owner:build" or accepted.get("source_commit") != manifest["source_commit"]
            or accepted.get("outputs") != [output]
            or observation.get("inspected_installer") != {output: manifest["installer_sha256"]}):
        raise ValueError("Workbench 安装文件清单与本轮打包来源不一致")
    return manifest


def observed_generated_files(observations: list[dict]) -> dict[str, str]:
    """Admit file creation or replacement only with a successful command and witnessed bytes."""
    if not any(row.get("source") == "command" and row.get("outer_exit") == 0 for row in observations):
        return {}
    generated = {}
    for row in observations:
        path, before, after = row.get("path"), row.get("before"), row.get("after")
        if not isinstance(path, str) or not isinstance(before, dict) or not isinstance(after, dict):
            continue
        digest = after.get("sha256")
        if after.get("state") != "file" or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            continue
        previous = before.get("sha256")
        if before.get("state") == "missing" or (
            before.get("state") == "file" and isinstance(previous, str)
            and _DIGEST.fullmatch(previous) and previous != digest
        ):
            generated[path] = digest
    return generated


@contextmanager
def observe_command(log, worker, call_event, accepted: AcceptedPackageCommand | None = None, *,
                    expected_negative=False):
    def publish_manifest(data):
        if not 0 < len(data) <= _MANIFEST_LIMIT:
            raise ValueError("Workbench 安装文件清单超过大小上限")
        digest = sha256(data).hexdigest()
        name = _installer_manifest_name(digest)
        path = log.artifact(name, data, preserve_versions=True)
        if path != f"artifacts/{name}":
            raise ValueError("Workbench 宿主安装文件清单的保留路径被占用")
        return {"path": path, "sha256": digest}

    execution: dict = {"accepted": accepted, "inspected": {}, "outputs": {}, "publish_manifest": publish_manifest}

    def record(observations, transcript):
        execution["streams"] = tuple(transcript.get(key, "") for key in ("stdout", "stderr"))
        if transcript:
            data = json.dumps(transcript, ensure_ascii=False).encode("utf-8")
            path = log.artifact(f"{worker.id}-command-{worker.delivery}-{call_event['ts']:.6f}.json",
                                data, preserve_versions=True)
            observations.append({"source": "journal", "transcript": path, "sha256": sha256(data).hexdigest()})
        execution["outputs"] = {entry["path"]: entry.get("after", {})
                                for entry in observations if "path" in entry}
        if accepted:
            execution["generated"] = observed_generated_files(observations)
        evidence = {"accepted_command": accepted.journal()} if accepted else {}
        if execution["inspected"]:
            evidence["inspected_installer"] = {redact_secrets(key): value
                                               for key, value in execution["inspected"].items()}
        if manifest := execution.get("installer_manifest"):
            (name, digest), = execution["inspected"].items()
            output = execution["outputs"].get(name, {})
            successful = any(entry.get("source") == "command" and entry.get("outer_exit") == 0 for entry in observations)
            if successful and output.get("state") == "file" and output.get("sha256") == digest:
                evidence["installer_manifest"] = manifest
                observations.append({"source": "installer_manifest", "artifact": manifest["path"],
                                     "sha256": manifest["sha256"]})
        log.append("command_observations", worker_id=worker.id, delivery=worker.delivery,
                   tool_call_id=call_event.get("tool_call_id"), call_ts=call_event["ts"], observations=observations,
                   **evidence)

    token = _observer.set(record)
    accepted_token = _accepted_command.set(accepted)
    execution_token = _command_execution.set(execution)
    try:
        with observe_environment_blockers(log, worker, call_event, expected_negative=expected_negative) as environment:
            yield execution
        execution.update(environment)
    finally:
        _command_execution.reset(execution_token)
        _accepted_command.reset(accepted_token)
        _observer.reset(token)


def record_command_observations(observations, transcript):
    sink = _observer.get()
    if sink is not None and observations:
        sink(observations, transcript)


def command_reflog_action():
    execution = _command_execution.get()
    return execution.get("reflog_action") if execution else None


def literal_invocations(command):
    if isinstance(command, (list, tuple)):
        if command and all(isinstance(part, str) for part in command):
            yield list(command)
        return
    if not isinstance(command, str):
        return
    # Only literal invocations. Quoted commit messages, diagnostics and source
    # text are data, even when they contain a semicolon and another command.
    separators = ";&|\n"
    lexer = shlex.shlex(command.replace("\\", "/"), posix=True, punctuation_chars=separators)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    argv: list[str] = []
    try:
        for token in lexer:
            if token and all(ch in separators for ch in token):
                if argv:
                    yield argv
                argv = []
            else:
                argv.append(token)
    except ValueError:
        return
    if argv:
        yield argv


def valid_argv(command) -> TypeGuard[list[str]]:
    return (isinstance(command, list) and bool(command)
            and all(isinstance(arg, str) and "\x00" not in arg for arg in command)
            and bool(command[0].strip()))


def project_argv(text):
    """Parse a single literal invocation. Never evaluate shell syntax in a check or preview."""
    if any(mark in text for mark in ("&", "|", ";", "<", ">", "`", "\n", "\r", "\0")):
        raise ValueError("一次只能执行一个入口，请分开列出命令")
    words = shlex.split(text.replace("\\", "/"))
    if not words:
        raise ValueError("需要项目脚本入口")
    return words


def normalize_run_command(command, shell) -> tuple[list[str] | str, bool | None]:
    """Decode legacy JSON argv before a caller decides whether it is formal or ordinary."""
    if isinstance(shell, str) and shell.lower() in {"true", "false"}:
        shell = shell.lower() == "true"
    if shell is not None and type(shell) is not bool:
        raise ValueError("shell 必须是布尔值，或者省略")
    if isinstance(command, str):
        encoded = command.lstrip()
        if shell is True or not (encoded.startswith("[") and encoded[1:].lstrip().startswith('"')):
            return command, shell
        try:
            command = json.loads(command)
        except (ValueError, RecursionError):
            raise ValueError('参数数组格式有误，请传 JSON 数组，例如 ["node","--version"]') from None
    if not valid_argv(command):
        raise ValueError("command 应为命令字符串或非空字符串数组")
    return command, shell


def delivery_succeeded(receipt):
    """A real zero exit cannot outweigh missing outputs or a failed integrity check."""
    return receipt.get("exit_code") == 0 and not receipt.get("missing") and not receipt.get("validation_error")


def shell_receipt(command, event):
    if isinstance(command, list) and all(isinstance(part, str) for part in command):
        command = " ".join(command)
    if not isinstance(command, str) or not isinstance(event.get("result"), str):
        return None
    output = event["result"].replace("\r\n", "\n")
    prefix = "$ " + command.replace("\r\n", "\n") + "\ncwd="
    if not output.startswith(prefix):
        # Older journals kept the serialized array in tool_call, but wrote
        # the actual argv to the command header. Still require an exact match.
        try:
            argv, _ = normalize_run_command(command, None)
        except ValueError:
            return None
        if not isinstance(argv, list):
            return None
        prefix = "$ " + " ".join(argv).replace("\r\n", "\n") + "\ncwd="
        if not output.startswith(prefix):
            return None
    header = re.match(r"([^\r\n]+)\nexit=(-?\d{1,10})(?:\n|$)", output[len(prefix):])
    if header:
        return {"cwd": header[1], "exitCode": int(header[2]), "output": output[len(prefix) + header.end():]}
    return None


def validate_expectation(case, name):
    code = case.get("expected_exit", 0)
    if type(code) is not int or not 0 <= code <= 255:
        raise ValueError(f"{name} 的 expected_exit 须为 0 至 255 的整数")
    diagnostic = case.get("expected_diagnostic")
    if code and (not isinstance(diagnostic, str) or not 1 <= len(diagnostic) <= 500 or not diagnostic.strip()):
        raise ValueError(f"{name} 的非零退出负测须声明精确 expected_diagnostic")
    if not code and "expected_diagnostic" in case:
        raise ValueError(f"{name} 的 expected_diagnostic 只用于非零退出负测")


def command_outcome(case, receipt, execution=None):
    """Match only observed program output, never the submitted command or appended metadata."""
    code = receipt["exitCode"] if receipt else None
    expected = case.get("expected_exit", 0)
    matched = code == expected
    if matched and expected:
        streams = (execution or {}).get("streams")
        if streams is None:
            text = receipt["output"].partition("\n@@COMMAND_OBSERVATIONS ")[0]
            streams = re.split(r"(?m)^(?:stdout|stderr):\n", text)[1:]
        matched = any(case["expected_diagnostic"] in stream for stream in streams)
    return {"exit_code": code, "expected_exit": expected, "passed": matched}
