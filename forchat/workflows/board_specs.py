"""Stable capabilities. Board snapshots belong to the conversation, not the schema."""

BOARD_SPEC = {
    "type": "function",
    "function": {
        "name": "board",
        "description": "列出共享需求、阻塞项、负责人和边界。尚未领任务的实现者先 claim 一项，用 report 交付，不能给别人指派。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "claim"]},
                "choices": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string"},
                    "description": "claim 时按意愿填写本批就绪任务的 ID 或末段键。只会选中其中一项，建议给出多个可接受的备选。",
                },
                "revision": {"type": "integer", "minimum": 1, "description": "可选。只认领这一版本。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


def allow_pool(params, template):
    fields = params["properties"]
    child = fields["children"]["items"]["properties"]
    names = [name for name in template.can_spawn if name != template.required_review]
    if not names:
        return
    role = {"type": "string", "enum": names}
    selection = role
    if "model" in child:
        selection = {
            "oneOf": [
                role,
                {
                    "type": "object",
                    "properties": {"template": role, "model": child["model"]},
                    "additionalProperties": False,
                    "required": ["template"],
                },
            ]
        }
    fields["pool"] = {
        "type": "array",
        "minItems": 1,
        "items": selection,
        "description": "开发时选择并行参与的实现模板，可重复。与 children 顺序无关。各人自己在共享任务板上认领，人数少于就绪项时自动补位。",
    }
    child["dedupe_key"] = {
        "type": "string",
        "description": "本层唯一短键，用于认领和引用，限字母、数字、中文、- 和 _。",
    }
    child["after"] = {
        "type": "array",
        "items": {"type": "string"},
        "description": "仅当必须等代码合入才能开工时填前置需求短键。能用约定和夹具先做就省略。",
    }
    child["write_scopes"] = {
        "type": "array",
        "items": {"type": "string"},
        "description": "预计要改的目录或路径，供其他人避开，不改变实际工作树权限。",
    }
    if "template" in child:
        child["template"]["description"] = "共享开发请省略，统一填顶层 pool。单独派独验或定向交接时指定。"
