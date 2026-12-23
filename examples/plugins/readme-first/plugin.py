"""An optional Agent and a separate, opt-in read-only tool policy."""


def register(ctx):
    standard = ctx.require("standard")

    @ctx.provide("agent_loop", label="先读项目说明")
    class Reader:
        def __init__(self, scope):
            self.base = standard(scope)
            self.read_first = "read" in scope["tools"] and not scope["resumed"]

        def __call__(self, event):
            if event["kind"] == "start" and self.read_first:
                self.read_first = False
                return {"op": "tool", "name": "read", "arguments": {"path": "README.md", "limit": 80}}
            return self.base(event)

        def close(self):
            if callable(close := getattr(self.base, "close", None)):
                close()

    @ctx.provide("tool_pipeline", label="只读检查")
    def read_only(scope):
        allowed = {"read", "glob", "grep", "report", "compress", "rename"}

        def inspect(event):
            if event["kind"] == "before" and event["name"] not in allowed:
                return {"deny": "本轮为只读检查，请用 read、grep 或 glob 核对文件。"}

        return inspect
