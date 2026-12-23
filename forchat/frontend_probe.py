"""The bounded argument contract for supplemental frontend observations."""

import re

RECEIPT_PATH = re.compile(r"artifacts/(?:candidate|probe|native-ipc)-[0-9a-f]{12}-[0-9a-f]{8}/receipt\.json")
REDUCED_MOTION_PREFERENCES = ("reduce", "no-preference")

_TEXT = {"type": "string", "maxLength": 256}
_NONEMPTY_TEXT = {**_TEXT, "minLength": 1}
_WAIT_TIME = {"type": "integer", "minimum": 0, "maximum": 2000}
_ACTION_FIELDS = {
    "selector": {**_NONEMPTY_TEXT, "pattern": r"\S"},
    "key": {**_NONEMPTY_TEXT, "pattern": r"\S|^ $", "description": "Playwright 按键名，例如 Space、Tab 或 Escape。"},
    "value": _TEXT,
    "text": _TEXT,
    "y": {"type": "integer", "minimum": -16384, "maximum": 16384},
    "ms": _WAIT_TIME,
    "wait_ms": _WAIT_TIME,
}
_VALUE_TYPES = {"object": (dict, "对象"), "array": (list, "数组"),
                "string": (str, "字符串"), "integer": (int, "整数"), "boolean": (bool, "布尔值")}
_COMPUTED_STYLES = [
    "background-color", "color", "filter", "opacity", "transform", "box-shadow",
    "outline-color", "outline-style", "outline-width", "outline-offset",
    "border-color", "border-width", "border-radius", "transition-duration",
    "font-size", "font-weight", "line-height", "width", "height", "animation-name", "animation-duration",
]
_ACTION_ARGUMENTS = {
    "click": (("selector",), ()),
    "hover": (("selector",), ()),
    "fill": (("selector", "value"), ()),
    "type": (("selector", "text"), ()),
    "press": (("key",), ("selector",)),
    "scroll": ((), ("y",)),
    "wait": ((), ("ms",)),
}
_ACTIONS = {
    kind: {
        "type": "object",
        "required": ["type", *required],
        "additionalProperties": False,
        "properties": {"type": {"type": "string", "enum": [kind]},
                       **{field: _ACTION_FIELDS[field] for field in (*required, *optional, "wait_ms")}},
    }
    for kind, (required, optional) in _ACTION_ARGUMENTS.items()
}
VIEWPORT_SCHEMA = {
    "type": "array", "minItems": 2, "maxItems": 2,
    "items": {"type": "integer", "minimum": 1, "maximum": 8192},
}
PROBE_SCHEMA = {
    "type": "object",
    "required": ["base_case_id"],
    "additionalProperties": False,
    "properties": {
        "base_case_id": {"type": "string", "minLength": 1, "description": "选取本实例已冻结的一个用例。"},
        "viewport": {**VIEWPORT_SCHEMA, "description": "视口 [宽,高]。省略时沿用冻结用例。"},
        "reduced_motion": {"type": "string", "enum": list(REDUCED_MOTION_PREFERENCES),
                           "description": "只在当前冻结浏览器配置系统动效偏好并实测媒体查询。"},
        "steps": {"type": "array", "maxItems": 12, "items": {"oneOf": list(_ACTIONS.values())}},
        "selectors": {"type": "array", "maxItems": 8, "items": _NONEMPTY_TEXT,
                      "description": "同动作一样使用 Playwright 选择器，记录各自的匹配数量，可用 :has-text()。"},
        "bounds": {"type": "boolean", "description": "true 时同时记录每个选择器第一项的像素边界。"
                                                    "未命中或不可测时 box 为 null。"},
        "computed_styles": {"type": "array", "minItems": 1, "maxItems": 8,
                            "items": {"type": "string", "enum": _COMPUTED_STYLES},
                            "description": "记录各选择器第一项的实际计算样式，未命中时为 null。"},
        "pointer_down": {**_ACTION_FIELDS["selector"],
                         "description": "最后对一个可见控件按住鼠标左键，记录实际状态和截图，"
                                        "默认不释放或 click。与 selectors 一起使用。"},
        "pointer_release": {"type": "boolean",
                            "description": "与 pointer_down 配合，实测按住后在同一位置松开。"
                                           "可能触发控件的 click，原图取自释放后。"},
    },
}


def _validate(value, shape, field):
    if "oneOf" in shape:
        kind = value.get("type") if isinstance(value, dict) else None
        if not isinstance(kind, str) or kind not in _ACTIONS:
            raise ValueError(f"{field}.type 可选：" + "、".join(_ACTIONS))
        _validate(value, _ACTIONS[kind], field)
        return
    value_type, label = _VALUE_TYPES[shape["type"]]
    if type(value) is not value_type:
        raise ValueError(f"{field} 须为{label}。")
    if value_type is dict:
        properties = shape["properties"]
        issues = [f"{field}.{key} 未声明" for key in value if key not in properties]
        issues += [f"{field}.{key} 必填" for key in shape["required"] if key not in value]
        if issues:
            raise ValueError("。".join(issues) + "。可用字段为 " + "、".join(properties) + "。")
        for key, child in value.items():
            _validate(child, properties[key], f"{field}.{key}")
    elif value_type is list:
        if not shape.get("minItems", 0) <= len(value) <= shape["maxItems"]:
            raise ValueError(f"{field} 须包含 {shape.get('minItems', 0)} 至 {shape['maxItems']} 项。")
        for index, child in enumerate(value):
            _validate(child, shape["items"], f"{field}[{index}]")
    elif value_type is str:
        if len(value) < shape.get("minLength", 0) or ("pattern" in shape and not re.search(shape["pattern"], value)):
            raise ValueError(f"{field} 须为非空字符串。")
        if "maxLength" in shape and len(value) > shape["maxLength"]:
            raise ValueError(f"{field} 须为不超过 {shape['maxLength']} 字的字符串。")
        if "enum" in shape and value not in shape["enum"]:
            raise ValueError(f"{field} 可选：" + "、".join(shape["enum"]))
    elif value_type is int and not shape["minimum"] <= value <= shape["maximum"]:
        raise ValueError(f"{field} 须为 {shape['minimum']} 至 {shape['maximum']} 的整数。")


def validate_probe(probe):
    _validate(probe, PROBE_SCHEMA, "probe")
    if "pointer_release" in probe and not probe.get("pointer_down"):
        raise ValueError("probe.pointer_release 须与 probe.pointer_down 一起使用。")
    if not probe.get("selectors") and (probe.get("computed_styles") or probe.get("pointer_down")):
        raise ValueError("使用 probe.computed_styles 或 probe.pointer_down 时，probe.selectors 须列出要观察的控件。")


def validate_viewport(viewport, field):
    _validate(viewport, VIEWPORT_SCHEMA, field)
