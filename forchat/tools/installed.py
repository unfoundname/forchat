"""Installed-app capabilities bound to the trusted project adapter of one run."""
from contextvars import ContextVar
import json

from ..installed_checks import ASSERTIONS, REQUIRED_STEP_OPERANDS
from ..registry import tool

current_delivery = ContextVar("installed_delivery", default=None)


_SCALAR = {"anyOf": [{"type": kind} for kind in ("string", "number", "boolean", "null")]}
_DATABASE_PROPERTIES = {
    "after_step": {"type": "integer", "minimum": 1,
                   "description": "从 1 开始计数。例如真正提交设置的操作是第 3 步 click，此处填 3。"},
    "table": {"type": "string"},
    "where": {"type": "object", "minProperties": 1, "additionalProperties": _SCALAR,
              "description": '定位唯一记录的列名和值，例如 {"key":"current"}。'},
    "column": {"type": "string"},
    "json_path": {"type": "array", "items": {"type": "string", "minLength": 1},
                  "description": '逐层取值的键数组，例如 ["settings","enabled"]；整列取 []。'},
    "equals": _SCALAR,
}


def _requires_step(*ops):
    return {"contains": {"properties": {"op": {"enum": list(ops)}}, "required": ["op"]}}


_PLAN_SCHEMA = {
    "type": "object",
    "required": ["case", "steps"],
    "additionalProperties": False,
    "properties": {
        "case": {"type": "string", "minLength": 1, "description": "当前这一个用例的稳定名称。"},
        "probe": {"type": "boolean", "description": "只有探索页面时设为 true。"},
        "restart": {"type": "boolean", "description": "隔离 Windows 正式验收须为 true，首启与复启均须有断言。"},
        "steps": {
            "type": "array", "minItems": 1, "maxItems": 60,
            "description": '每个操作或断言独占一个步骤，例如 {"op":"visible","selector":"main"}；inspect 只观察界面。',
            "items": {
                "type": "object", "required": ["op"], "additionalProperties": False,
                "allOf": [
                    {"if": {"properties": {"op": {"enum": list(ops)}}, "required": ["op"]},
                     "then": {"required": [name]}}
                    for name, ops in REQUIRED_STEP_OPERANDS.items()
                ],
                "properties": {
                    "op": {"type": "string", "enum": ["inspect", "click", "fill", "press", *sorted(ASSERTIONS)]},
                    "visit": {"type": "integer", "enum": [1, 2],
                              "description": "1 仅首启，2 仅复启且需要 restart=true，省略则每次启动均执行。"},
                    "label": {"type": "string"},
                    "selector": {"type": "string", "description": "元素选择器，也可用 role 与 name 定位。"},
                    "role": {"type": "string"},
                    "name": {"type": "string"},
                    "exact": {"type": "boolean"},
                    "key": {"type": "string", "description": "press 必填的按键。"},
                    "attr": {"type": "string", "description": "attr 和 css 必填的目标属性名。"},
                    "value": {"anyOf": [{"type": "string"}, {"type": "integer"}],
                              "description": "fill、text、attr、css、value、count、url 必填，例如期望文本或计数。"},
                },
            },
        },
        "seed": {"type": "array", "items": {
            "type": "object", "required": ["table", "values"],
            "properties": {"table": {"type": "string"},
                           "values": {"type": "object", "additionalProperties": _SCALAR,
                                      "description": "测试数据。字符串内的 {i} 按行替换。"},
                           "repeat": {"type": "integer", "minimum": 1}},
        }},
        "fresh_profile": {"type": "boolean", "description": "从空白真实 SQLite 配置验证一次实际点击的落盘。"},
        "database_check": {
            "type": "object", "required": list(_DATABASE_PROPERTIES), "additionalProperties": False,
            "properties": _DATABASE_PROPERTIES,
        },
    },
    "allOf": [
        {"if": {"properties": {"probe": {"const": True}}, "required": ["probe"]},
         "else": {"properties": {"steps": {"allOf": [
             _requires_step("click"), _requires_step(*sorted(ASSERTIONS)),
         ]}}}},
        {"if": {"properties": {"fresh_profile": {"const": True}}, "required": ["fresh_profile"]},
         "then": {"required": ["database_check"], "properties": {"seed": {"maxItems": 0}}}},
    ],
}


def _invoke(method, **kwargs):
    service = current_delivery.get()
    if service is None:
        return "错误：此运行没有绑定受信任的项目安装适配器。请从项目的安装交付入口启动。"
    result = getattr(service,method)(kwargs)
    return result if isinstance(result,str) else json.dumps(result,ensure_ascii=False)


@tool(description="构建或复用本项目的安装包，锁定安装文件与实际载荷指纹。")
def freeze_installer():
    return _invoke("freeze")


@tool(description="对本运行的项目源码执行已绑定的类型检查。")
def typecheck():
    return _invoke("check_types")


@tool(description="读同一运行真实验收回执，index 从 0 起，每页四步，各步用 image_available 标示有无实拍。"
                  "image=true 取该步实拍，已通过的 SQLite 断言返回核对值且 image_available=false。"
                  "schema=true 读数据库列名。")
def inspect_acceptance(receipt: str, index: int = 0, image: bool = False, schema: bool = False):
    return _invoke("inspect",receipt=receipt,index=index,image=image,schema=schema)


@tool(description="在隔离目录安装同一冻结候选并执行一个用例。正式用例同时包含实际 click 和独立断言步骤。"
                  "需要观察界面时用 probe；每步返回实际值及截图。同一个用例复验沿用 case 名。",
      params={"plan": _PLAN_SCHEMA, "revision_reason": "修改同名计划时说明具体原因。此字段与 candidate、plan 同层。"})
def verify_installed(candidate: str, plan: dict, revision_reason: str = ""):
    return _invoke("verify",candidate=candidate,plan=plan,revision_reason=revision_reason)
