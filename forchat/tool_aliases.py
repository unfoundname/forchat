"""Model-facing names for selected existing tools."""

import re

TOOL_ALIASES = {"edit": "edit_file", "write": "write_file"}
LEGACY_TERMINALS = frozenset({"run_command", "run_shell"})


def current_tool_name(name: str) -> str:
    """Migrate saved definitions. Legacy names are never registered as callable tools."""
    return "bash" if name in LEGACY_TERMINALS else name


def current_tool_names(names) -> list[str]:
    return list(dict.fromkeys(current_tool_name(name) for name in names))


def current_tool_limits(limits: dict) -> dict:
    # Old evaluation fixtures often granted N executions and separately disabled
    # the retired shell spelling. Keep the primary limit, counting all spellings.
    result = {name: value for name, value in limits.items() if name not in LEGACY_TERMINALS}
    for key in ("run_command", "run_shell"):
        if key in limits:
            result.setdefault("bash", limits[key])
    return result


def resumed_tool_context(messages: list[dict]) -> list[dict]:
    """Present saved tool identifiers to a new turn without changing user text or journal entries."""
    visible = list(messages)
    for index, message in enumerate(messages):
        if message.get("role") == "tool" and message.get("name") in LEGACY_TERMINALS:
            visible[index] = {**message, "name": "bash"}
        if message.get("role") != "assistant" or not message.get("tool_calls"):
            continue
        calls = list(message["tool_calls"])
        for pos, call in enumerate(calls):
            function = call.get("function") or {}
            if function.get("name") in LEGACY_TERMINALS:
                calls[pos] = {**call, "function": {**function, "name": "bash"}}
        visible[index] = {**message, "tool_calls": calls}
    return visible


def current_instructions(text: str) -> str:
    if not isinstance(text, str):
        return text
    return re.sub(r"(?<![\w./\\])(?:run_command|run_shell)(?![\w/\\]|\.py\b)", "bash", text, flags=re.ASCII)


def concrete_tool_name(name: str) -> str:
    return TOOL_ALIASES.get(name, name)


def with_tool_aliases(names: set[str]) -> set[str]:
    names = set(current_tool_names(names))
    return names | {alias for alias, target in TOOL_ALIASES.items() if target in names}
