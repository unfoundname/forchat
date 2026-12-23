"""A workflow-owned restriction on the existing bash tool."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..check_evidence import candidate_fingerprints
from ..check_specs import relative_check_path
from ..command_result import valid_argv
from ..preview_spec import PreviewSpec
from ..primitives.workspace import pinned_file
from .dispatch_paths import worker_tool_paths


@dataclass(frozen=True)
class ScopedCommand:
    argv: tuple[str, ...]
    declared_outputs: tuple[tuple[str, str | None], ...] = ()
    preview: PreviewSpec | None = None
    inputs: tuple[str, ...] = ()

    @property
    def outputs(self) -> tuple[str, ...]:
        return tuple(path for path, _ in self.declared_outputs)

    @property
    def reuse_outputs(self) -> bool:
        return bool(self.declared_outputs and self.declared_outputs[0][1] is not None)

    def current_outputs(self, root: Path) -> dict[str, str] | None:
        actual = candidate_fingerprints(root, list(self.outputs))
        return actual if actual == dict(self.declared_outputs) else None

    def to_config(self) -> list[str] | dict:
        command = list(self.argv)
        if self.preview:
            return {"command": command, "preview": self.preview.to_config()}
        if self.reuse_outputs:
            return {"command": command, "reuse_outputs": True,
                    "outputs": [{"path": path, "sha256": digest} for path, digest in self.declared_outputs]}
        if self.inputs:
            return {"command":command, "outputs":list(self.outputs), "inputs":list(self.inputs)}
        return {"command": command, "outputs": list(self.outputs)} if self.outputs else command


def command_output_state(root, case):
    # A deterministic build may write identical bytes. Require evidence that
    # each declared producer actually touched its output in this invocation.
    state = {}
    for path in case.get("outputs", []):
        target = root / path
        try:
            stat = target.stat() if target.resolve().is_relative_to(root) and target.is_file() else None
        except (ValueError, OSError, RuntimeError):
            stat = None
        state[path] = (stat.st_ino, stat.st_mtime_ns, stat.st_size) if stat else None
    return state


def _declared_outputs(values, reuse) -> tuple[tuple[str, str | None], ...]:
    if type(reuse) is not bool or not isinstance(values, list) or not values:
        raise ValueError("command_scope 需要布尔 reuse_outputs 和非空 outputs")
    by_path: dict[str, str | None] = {}
    for item in values:
        if reuse:
            try:
                path, digest = pinned_file(item)
            except ValueError as exc:
                raise ValueError("command_scope 复用要求每个输出声明 path 和 sha256") from exc
        else:
            path, digest = item, None
        if (not relative_check_path(path) or Path(path).as_posix() == "."
                or any(char in path for char in "*?\x00")):
            raise ValueError("command_scope.outputs 必须是具体的工作区相对文件路径")
        normalized = Path(path).as_posix()
        if normalized in by_path and by_path[normalized] != digest:
            raise ValueError("command_scope 同一路径的 sha256 声明冲突")
        by_path[normalized] = digest
    return tuple(by_path.items())


def parse_command_scope(value, *, merged_offers=False, delivery=False) -> tuple[ScopedCommand, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError("command_scope 必须是非空命令列表")
    offers: dict[tuple[str, ...], list[ScopedCommand]] = {}
    for entry in value:
        outputs: tuple[tuple[str, str | None], ...] = ()
        inputs: tuple[str, ...] = ()
        preview = None
        if isinstance(entry, dict) and (delivery or merged_offers) and set(entry) == {"command", "preview"}:
            preview = PreviewSpec.parse(entry["preview"], entry["command"])
            entry = entry["command"]
        elif isinstance(entry, dict):
            if (delivery or merged_offers) and "inputs" in entry:
                raw = entry["inputs"]
                if (not isinstance(raw,list) or not 1 <= len(raw) <= 128 or any(
                        not relative_check_path(path) or Path(path).as_posix()=="."
                        or any(c in path for c in "*?:\\\x00") or ".git" in Path(path).parts
                        for path in raw)):
                    raise ValueError("inputs 须为 1 到 128 个仓库内的具体相对路径或目录")
                inputs = tuple(sorted({Path(path).as_posix() for path in raw}))
                entry = {key:value for key,value in entry.items() if key!="inputs"}
            if not {"command", "outputs"} <= set(entry) <= {"command", "outputs", "reuse_outputs"}:
                raise ValueError("command_scope 对象需要 command 和非空 outputs")
            outputs = _declared_outputs(entry["outputs"], entry.get("reuse_outputs", False))
            entry = entry["command"]
        if not valid_argv(entry):
            raise ValueError("command_scope 的命令必须是非空参数数组")
        command = ScopedCommand(tuple(entry), outputs, preview, inputs)
        offers.setdefault(command.argv, []).append(command)
    commands = []
    for group in offers.values():
        previews = [(c.preview, c) for c in group if c.preview is not None]
        if previews:
            # For an identical entry point the label is only a local handle.
            # A stable choice also keeps the same preview through a replay.
            if (len(previews) != len(group)
                    or len({(p.health, p.instances) for p, _ in previews}) != 1):
                raise ValueError("同一预览命令的用途、健康检查路径或实例数冲突，请核对 preview.health 和 instances")
            commands.append(min(previews, key=lambda entry: entry[0].name)[1])
            continue
        # One producer must explicitly promise every output. Never synthesize
        # a wider command or relax a pinned digest from an unrelated offer.
        full = max(group, key=lambda c: (len(c.declared_outputs), len(c.inputs)))
        for entry in group:
            if entry == full:
                continue
            if (not merged_offers or full.reuse_outputs or entry.reuse_outputs
                    or (entry.outputs and not set(entry.inputs) <= set(full.inputs))
                    or not set(entry.declared_outputs) <= set(full.declared_outputs)):
                raise ValueError("command_scope 同一命令的 outputs 声明冲突")
        commands.append(full)
    return tuple(commands)


def scoped_command_spec(commands: tuple[ScopedCommand, ...] = ()) -> dict:
    description = "执行本模板获授权的命令并返回回执。按宿主提供的参数数组原样提交。"
    argv: dict = {"type": "array", "items": {"type": "string"}}
    if commands:
        argv["enum"] = [list(command.argv) for command in commands]
    if any(command.reuse_outputs for command in commands):
        description += "设置了复用的命令会核对现有文件。回执已有实际路径和匹配哈希时，直接使用文件。"
    return {
        "type": "function",
        "function": {
            "name": "bash",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {"command": argv},
                "required": ["command"],
                "additionalProperties": False,
            },
        },
    }


def match_scoped_command(commands: tuple[ScopedCommand, ...], args: dict) -> ScopedCommand | None:
    command = args.get("command")
    if set(args) != {"command"} or not valid_argv(command):
        return None
    argv = tuple(command)
    return next((item for item in commands if item.argv == argv), None)


def formal_command_options_problem(args: dict, binding: dict, root: Path) -> str | None:
    if set(args) - {"command", "cwd", "timeout_seconds", "shell", "show_window", "observe_outputs", "output_contains"}:
        return "正式命令包含未识别的选项。"
    if "shell" in args and args["shell"] is not False:
        return "正式命令须直接执行已登记的参数数组，省略 shell 或传 false。"
    timeout = args.get("timeout_seconds", 120)
    if type(timeout) not in (int, float) or not 1 <= timeout <= 600:
        return "正式命令的 timeout_seconds 须为 1–600 秒的数字。"
    if type(args.get("show_window", False)) is not bool:
        return "正式命令的 show_window 须为布尔值。"
    default_cwd = worker_tool_paths(binding, "bash", {}).get("cwd", "")
    cwd = worker_tool_paths(binding, "bash", args).get("cwd", "")
    try:
        if isinstance(cwd, str) and (root / cwd).resolve() == (root / default_cwd).resolve():
            return None
    except (OSError, RuntimeError, ValueError):
        pass
    return "正式命令须在派单绑定的工作目录执行，省略 cwd 即可。"


def validate_planned_command_scope(plan, commands: tuple[ScopedCommand, ...] | None) -> None:
    """Allow a frozen plan to select, but never expand, the template's argv."""
    if not commands:
        return
    allowed = {command.argv for command in commands}
    if disallowed := [case["name"] for case in plan["acceptance_cases"] if tuple(case["command"]) not in allowed]:
        raise ValueError("命令超出模板 command_scope 授权：" + "、".join(disallowed))
