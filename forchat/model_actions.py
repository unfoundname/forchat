"""One public model vocabulary over granular workflow permissions."""
from __future__ import annotations

import re
from contextvars import ContextVar
from copy import deepcopy
from typing import NamedTuple


class OutputOptions(NamedTuple):
    direct_retry: bool = False
    max_output_tokens: int | None = None

    def limit(self, configured):
        return min((v for v in (configured, self.max_output_tokens) if v is not None), default=None)


output_options = ContextVar("model_output_options", default=OutputOptions())
VISUAL_MCP = "mcp__visual__analyze"
ACTIONS = {
    VISUAL_MCP: {"crop": "image_crop", "diff": "image_diff", "montage": "image_montage",
                 "palette": "image_palette", "validate": "image_validate"},
    "browser": {"interact": "page_interact", "screenshot": "page_screenshot", "element": "page_element_screenshot",
                "text": "page_text", "layout": "page_layout", "components": "page_components",
                "outline": "page_outline", "diff": "layout_diff"},
    "inspect": {"report": "read_worker_report", "status": "inspect_worker", "plan": "read_worker_plan"},
    "record": {"read": "read_state", "plan": "write_plan", "note": "write_note"},
    "contract": {"read": "read_contracts", "write": "write_contract", "propose": "propose_contract_change",
                 "decide": "decide_contract_change", "verify": "verify_contract", "coverage": "check_contract_coverage"},
}
_DESCRIPTIONS = {
    VISUAL_MCP: "按需启动视觉分析 MCP。crop 裁剪，diff 像素对比，montage 拼图，palette 配色对比，validate 尺寸和黑边检查。",
    "browser": "同一 Worker 共用一个页面。首次填 path（工作树内 HTML）或 url，再次操作可省略入口。"
               "text 读正文，layout 量布局，element 截取 selector。"
               "点击和填写要唯一命中。列表里同名控件先限定目标行，确认次序后可用 >> nth=0 选第一项。"
               "改变窗口宽高会保留当前页面和输入，reset=true 才重新从入口开始。以本次可用 action 为准。",
    "inspect": "查看 worker_id 的报告、执行状态或计划。报告翻页按 next 提供的参数继续读取。",
    "record": "自己的工作记录。read 查计划或笔记，plan 用 steps 更新计划，note 按 key 保存 value。",
    "contract": "查看或约定共享接口。write 用 key、content 发布。修改他人的版本时用 propose 给出完整内容和理由，"
                "仅主控能 decide。按 action 可选项操作。",
}
HIDDEN = {"read_plan_history", "restart", "read_facts", "write_fact", "screenshot"}
_GRANTS = {
    "dispatch": ("spawn_batch",), "wait": ("wait_workers",), "send": ("send_worker",),
    "inspect": ("read_worker_report", "inspect_worker"),
    "browser": tuple(op for op in ACTIONS["browser"].values() if op != "page_screenshot"),
    "record": tuple(ACTIONS["record"].values()),
    "contract": ("read_contracts",),
    VISUAL_MCP: tuple(ACTIONS[VISUAL_MCP].values()),
}


def operation_grants(names):
    """New packages may name a whole interface. Existing narrow grants stay narrow."""
    return list(dict.fromkeys(op for name in names for op in _GRANTS.get(name, (name,))))


NAMES = {
    "spawn": "dispatch", "spawn_batch": "dispatch", "send_worker": "send", "wait_workers": "wait",
    "write_file": "write", "edit_file": "edit", "read_image": "read", "update_worker_status": "rename",
    "git": "bash", "read_plan": "record",
    **{op: name for name, commands in ACTIONS.items() for op in commands.values()},
}


def model_names(operations):
    return list(dict.fromkeys(NAMES.get(k, k) for k in operations if k not in HIDDEN))


_LABELS = {k:v for k,v in NAMES.items() if k not in {"git", "spawn"}}
_LABELS.update({op: f"{name}({'view' if name=='inspect' else 'action'}='{action}')"
                for name, choices_by_name in ACTIONS.items() for action, op in choices_by_name.items()
                if op != "page_interact"})
_LABELS.update(spawn="dispatch", read_plan="record(action='read')", read_facts="工作记录",
               write_fact="工作记录", read_plan_history="计划历史", restart="宿主恢复")
_MENTION = re.compile(r"(?<![a-zA-Z0-9_./:-])(" + "|".join(_LABELS) + r")(?![a-zA-Z0-9_./:-])")


def model_text(text):
    """Translate host instructions only. File contents and tool arguments keep their original bytes."""
    return _MENTION.sub(lambda m: _LABELS[m.group(1)], text)


def choices(name, operations):
    allowed = {choice: op for choice, op in ACTIONS[name].items() if op in operations}
    if name == "record" and "read" not in allowed and "read_plan" in operations:
        allowed["read"] = "read_plan"
    if name == "browser" and "interact" in allowed:
        allowed["screenshot"] = allowed["interact"]
    return allowed


def action_spec(name, functions):
    options = choices(name, functions)
    field = "view" if name == "inspect" else "action"
    props: dict[str, dict] = {field: {"type": "string", "enum": list(options)}}
    required = []
    if name == "browser":
        if set(options) - {"diff"}:
            props["reset"] = {"type": "boolean"}
        if "interact" not in options and len(options) > 1:
            required.append(field)
    elif name != "inspect":
        required.append(field)
    else:
        required.append("worker_id")
    hints = []
    for action, operation in options.items():
        params = functions[operation]["parameters"]
        fields = params.get("properties", {})
        for key, value in fields.items():
            props.setdefault(key, deepcopy(value))
        needed = [k for k in params.get("required", []) if k not in required]
        if needed and name != "browser":
            hints.append(f"{action} 需 {', '.join(needed)}")
    if name == "browser" and set(options) - {"diff"}:
        props.setdefault("path", {"type":"string", "description":"本工作树的静态 HTML 入口。"})
        if {"layout", "text", "components"}.intersection(options):
            props["selectors"] = {"type":"array", "items":{"type":"string"},
                                  "description":"text、components 和 layout 可用一组 CSS 选择器，layout 最多返回 80 个可见元素。"}
        if "layout" in options:
            props["include_fonts"] = {"type":"boolean", "description":"测量首个可见匹配元素的实绘字体，可与截图合用。"}
        if "components" in options or "text" in options:
            props["selector"] = {"type":"string", "description":"CSS 选择器。text 读匹配项，components 列组件，layout 可测多项，element 截首个可见元素。"}
        if "interact" in options:
            hints.append("interact 执行 actions 后自动截图。layout、text 可先执行 actions 再测量或读文本，用 checkpoints 同时截图，直接填验收项名称。")
            props["hide_scrollbars"] = {"type":"boolean", "description":"本次截图临时隐藏滚动条。"}
            if "outline" in options:
                props["include_navigation"] = {"type":"boolean", "description":"可在 interact、outline 同时读取导航链接。"}
        if "motion" in props:
            props["motion"] = {"type":"object", "description":"动效测量，传 id、selector、trigger、sample_ms、settled_ms 和 assertions。"}
    return {"type":"function", "function":{
        "name":name, "description":_DESCRIPTIONS[name] + "。".join(hints),
        "parameters":{"type":"object", "properties":props, "required":required, "additionalProperties":False},
    }}


def action_call(name, args, operations):
    options = choices(name, operations)
    field = "view" if name == "inspect" else "action"
    action = args.get(field)
    if name == "browser" and "text" in args:
        value = args.get("text")
        if action not in (None, "text", "interact") or "text" not in options:
            raise ValueError("此动作不支持文本读取，需授权 browser 的 text 操作。")
        args = {k: v for k, v in args.items() if k != "text"}
        if action is None:
            action = "interact" if "actions" in args or "checkpoints" in args else "text"
        if value is not True and value not in ("true", "1"):
            if not isinstance(value, str) or not value.strip() or {"selector", "selectors"} & args.keys():
                raise ValueError("读取文本请用 action=text 和 selector，输入文字请使用 interact 的 actions。")
            args["selectors"] = [value]
        if action == "interact":
            args.setdefault("max_chars", 8000)
    if action is None and options and (name == "inspect" or "interact" in options or len(options) == 1):
        action = next(iter(options))
    if not isinstance(action, str) or action not in options:
        raise ValueError(f"{name} 的 {field} 只能选本模板授权的操作：{', '.join(options) or '无'}")
    op = options[action]
    payload = {k: v for k, v in args.items() if k != field}
    if name == "browser":
        if payload.get("collect_only") is False:
            payload.pop("collect_only")
        if "collect_only" in payload:
            raise ValueError("browser 没有单独的 collect_only 模式。请用 text 或 layout 读取，操作页面用 interact。")
        stamps = payload.get("checkpoints")
        if isinstance(stamps, str) and stamps.strip().startswith("["):
            import json
            try:
                labels = json.loads(stamps)
            except ValueError:
                labels = None
            if isinstance(labels, list) and labels and all(isinstance(label, str) for label in labels):
                payload["checkpoints"] = labels
        if "wait_ms" in payload:
            settle = payload.pop("wait_ms")
            if payload.get("settle_ms", settle) != settle:
                raise ValueError("wait_ms 和 settle_ms 不一致，请只传 settle_ms")
            payload["settle_ms"] = settle
        if payload.get("checkpoints") == []:
            payload.pop("checkpoints")
        if op in ("page_layout", "page_text") and isinstance(payload.get("selector"), list):
            labels = payload.pop("selector")
            if ("selectors" in payload or not labels
                    or not all(isinstance(label, str) and label.strip() for label in labels)):
                raise ValueError("使用 selector 或非空 selectors 数组，任选其一")
            payload["selectors"] = labels
        if op in ("page_layout", "page_text") and "actions" in payload and "page_interact" not in operations:
            raise ValueError("执行动作需要浏览器交互权限")
        if op in ("page_layout", "page_text") and any(k in payload for k in ("output", "checkpoints", "name")):
            if "page_interact" not in operations:
                raise ValueError("同时出图需要浏览器交互权限")
            if op == "page_text":
                payload.setdefault("max_chars", 8000)
                if "selector" in payload and "selectors" not in payload:
                    payload["selectors"] = [payload.pop("selector")]
            else:
                payload.setdefault("include_fonts",False)
            op = "page_interact"  # Same snapshot, path checks and output receipt.
        if ("include_fonts" in payload or (op=="page_interact" and "selector" in payload)) and "page_layout" not in operations:
            raise ValueError("此模板未授权布局测量")
        if op == "page_interact" and payload.get("include_navigation") and "page_outline" not in operations:
            raise ValueError("此模板未授权导航链接读取")
    return op, payload


def git_spec():
    return {"type":"function", "function":{
        "name":"bash", "description":"本模板只授权受限 Git 命令。传 command 参数数组，首项为 git。",
        "parameters":{"type":"object", "required":["command"], "additionalProperties":False,
                      "properties":{"command":{"type":"array", "items":{"type":"string"}, "minItems":2},
                                    "cwd":{"type":"string"}}},
    }}


def git_request(args):
    command = args.get("command")
    if (not isinstance(command, list) or len(command) < 2 or command[0] != "git"
            or not all(isinstance(arg, str) for arg in command) or set(args) - {"command", "cwd"}):
        return None
    return {"args": command[1:], **({"cwd": args["cwd"]} if "cwd" in args else {})}
