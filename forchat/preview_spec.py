"""Serializable declaration shared by ordinary bash and integrated preview handoffs."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

HEALTH_PATH = re.compile(r"/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]*\Z")
_NAME = re.compile(r"[\w-]{1,48}\Z")
PREVIEW_SCHEMA: dict = {
    "type": "object", "additionalProperties": False, "required": ["name"],
    "description": "仅用于本机 HTTP 预览。command 传项目脚本参数数组。宿主为每个实例分配独立目录和端口，"
                   "替换 {host}、{port}、{data}、{index}，同时设置 HOST、PORT、DATA_DIR。"
                   "只绑定 127.0.0.1。收到就绪 URL 后可直接结束 Worker。原样重试可复用。",
    "properties": {
        "name": {"type": "string", "pattern": _NAME.pattern.replace(r"\Z", "$")},
        "health": {"type": "string", "description": "本机健康检查路径，默认 /，应返回 HTTP 2xx"},
        "instances": {"type": "integer", "minimum": 1, "maximum": 16, "default": 1},
    },
}


@dataclass(frozen=True)
class PreviewSpec:
    name: str
    health: str = "/"
    instances: int = 1

    @classmethod
    def parse(cls, spec, command):
        if not isinstance(spec, dict) or not {"name"} <= spec.keys() <= PREVIEW_SCHEMA["properties"].keys():
            raise ValueError("preview 需要 name，可选 health 和 instances")
        values = cls(**spec)
        if not isinstance(values.name, str) or not _NAME.fullmatch(values.name):
            raise ValueError("预览名限 1 至 48 个文字、数字、下划线或连字符")
        if not isinstance(values.health, str) or not HEALTH_PATH.fullmatch(values.health) or ".." in values.health:
            raise ValueError("预览健康检查只填本机路径，如 /api/health")
        if type(values.instances) is not int or not 1 <= values.instances <= 16:
            raise ValueError("预览实例数须在 1 到 16 之间")
        if (not isinstance(command, (list, tuple)) or len(command) < 2
                or not all(isinstance(v, str) for v in command)):
            raise ValueError("托管预览需要项目脚本参数数组")
        if command[0] in ("node", "python"):
            if command[1].startswith("-") or "{" in command[1]:
                raise ValueError("预览入口请使用已有本地脚本")
        elif not (len(command) >= 3 and command[0] in ("npm", "pnpm") and command[1] == "run"
                  and re.fullmatch(r"[\w][\w:.-]*", command[2])):
            raise ValueError("请使用 node、python 项目脚本或本包的 npm/pnpm run 入口")
        elif command[0] == "npm" and len(command) > 3 and command[3] != "--":
            raise ValueError("npm 会自行解析额外选项。请用 npm run 脚本名 -- --port {port} 把参数交给预览脚本。")
        for index, arg in enumerate(command):
            key, sep, val = arg.partition("=")
            if key in ("--host", "--bind", "--listen", "--port", "-p"):
                value = val if sep else next(iter(command[index + 1:]), "")
                valid = ("{port}", "0") if key in ("--port", "-p") else ("{host}", "127.0.0.1")
                if value not in valid:
                    raise ValueError("预览仅允许 --host {host} 和 --port {port}，由宿主分配 127.0.0.1 回环地址")
        return values

    def to_config(self):
        return asdict(self)

    @staticmethod
    def launch_arguments(argv, host, port, data, number):
        # npm consumes the separator. pnpm forwards it to the script, where
        # option parsers would stop before seeing the assigned port.
        if (len(argv) > 4 and argv[1] == "run" and argv[3] == "--"
                and re.fullmatch(r"pnpm(?:\.exe|\.cmd)?", re.split(r"[/\\]", argv[0])[-1], re.I)):
            argv = [*argv[:3], *argv[4:]]
        if len(argv) > 1 and argv[1].replace("\\", "/").removeprefix("./") == "node_modules/vite/bin/vite.js":
            argv = list(argv)
            options = {v.partition("=")[0] for v in argv[2:]}
            if "--host" not in options:
                argv += ["--host", "{host}"]
            if not {"--port", "-p"}.intersection(options):
                argv += ["--port", "{port}"]
            if "--strictPort" not in options:
                argv.append("--strictPort")
        bound = []
        for i, word in enumerate(argv):
            if word in ("--port=0", "-p=0"):
                word = word[:-1] + "{port}"
            elif word == "0" and i and argv[i - 1] in ("--port", "-p"):
                word = "{port}"
            bound.append(word.replace("{port}", str(port)).replace("{host}", host)
                         .replace("{index}", str(number)).replace("{data}", str(data)))
        return bound
