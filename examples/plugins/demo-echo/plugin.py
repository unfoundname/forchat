"""Minimal manifest-v2 tool plugin."""


def register(ctx):
    @ctx.tool(
        "echo",
        description="Echo input text.",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    )
    def echo(text: str) -> str:
        return text
