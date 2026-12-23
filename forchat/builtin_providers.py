"""Default plugins. Registration is identical to an application mounting its own plugin."""
from __future__ import annotations

import os

from .providers.deepseek import DEFAULT_MODEL
from .providers.responses import OPENAI_MODELS


def _model(protocol):
    def register(ctx):
        def provider(profile):
            from .providers.deepseek import DeepSeekProvider
            return DeepSeekProvider(**profile)
        defaults = {"deepseek": [DEFAULT_MODEL], "openai": list(OPENAI_MODELS), "compatible": []}
        ctx.provide("model", provider, configurable=True, models=defaults[protocol])
    return register


class _SystemShell:
    """Preserve the existing per-command POSIX shell path."""
    def execute(self, request):
        from pathlib import Path

        from . import subproc
        from .tools.run_command import _shell_argv
        command = request["command"]
        argv = _shell_argv(command) if isinstance(command, str) else command
        if argv is None:
            raise ValueError("找不到可用的系统终端")
        result = subproc.run(argv, cwd=Path(request["cwd"]), timeout=request["timeout"],
                             env_defaults=request["defaults"])
        return {"exit_code":result.returncode, "stdout":result.stdout, "stderr":result.stderr}

    def close(self):
        pass


def terminal(ctx):
    def open_shell(options):
        if os.name != "nt":
            return _SystemShell()
        from .powershell_session import PowerShellSession
        return PowerShellSession(options["stopped"], output=options.get("output"),
                                 environment=options.get("environment"))
    ctx.provide("terminal", open_shell)


def compression(ctx):
    @ctx.provide("compression")
    def choose(request):
        if request["mode"] == "manual":
            return {"summary": request["summary"]}
        if os.environ.get("FORCHAT_COMPACT_LLM", "1") != "1":
            return {"mode": "digest"}
        return {"mode": "model", "instruction": (
            "请仅输出给下一轮的交接摘要，300 字以内。保留已确认事实、修改路径、"
            "验收证据、未决问题与下一步，不调用工具。"
            f"当前交付任务：{request['task']}。最新澄清：{request['instruction']}")}


def agent(ctx):
    from .primitives.retry_policy import agent_action

    @ctx.provide("agent_loop")
    class React:
        """Ask the model for a step, execute complete proposals and retry incomplete replies."""
        def __init__(self, scope):
            self.attempts = 0

        def __call__(self, event):
            kind = event["kind"]
            if kind in ("proposal", "recovered"):
                self.attempts = 0
            elif kind == "text":
                self.attempts += 1
            return {"op": agent_action(kind, self.attempts)}


def install(runtime):
    runtime.mount("react", agent, label="标准 Agent", provides=["agent_loop"], defaults=["agent_loop"])
    for name, label in (("deepseek", "DeepSeek"), ("openai", "OpenAI"), ("compatible", "OpenAI 兼容服务")):
        runtime.mount(name, _model(name), label=label, provides=["model"],
                      defaults=["model"] if name == "deepseek" else [])
    runtime.mount("powershell" if os.name == "nt" else "shell", terminal,
                  label="PowerShell" if os.name == "nt" else "本机终端",
                  provides=["terminal"], defaults=["terminal"], permissions=["process"])
    runtime.mount("standard", compression, label="自动摘要与原文归档",
                  provides=["compression"], defaults=["compression"])
