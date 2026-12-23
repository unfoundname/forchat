"""Route PATH-based pnpm inside PowerShell, Node and Python to the same Heavy installation."""
from contextlib import contextmanager
from contextvars import copy_context
import json
import os
from pathlib import Path
import shutil
import threading
import time
from uuid import uuid4

from .atomic_file import read_regular_file, write_atomic_text
from .isolation import current
from .heavy_node_commands import install_arguments
from .tools.run_command import _resolve_executable
from .workspace_pnpm import workspace_project_root


@contextmanager
def nested_pnpm(cwd, timeout, root, install, checking=False):
    tree = Path(cwd).resolve()
    while tree != root and tree.is_relative_to(root) and not (tree / "package.json").is_file():
        if (tree / ".git").exists():
            break
        tree = tree.parent
    if not tree.is_relative_to(root) or not (tree / "package.json").is_file():
        yield {}
        return
    if current() and (current().process == "none" or current().filesystem not in ("workspace","temp")):
        yield {}
        return
    gateway = root / ".forchat-sandbox-tmp" / ("pnpm-" + uuid4().hex)
    if gateway.resolve() != gateway:
        raise ValueError("pnpm gateway path resolves outside the workspace")
    gateway.mkdir(parents=True)
    runtime_tree = workspace_project_root(tree, root)
    pinned = runtime_tree / "node_modules/.forchat-runtime/node.exe"
    if pinned.is_file() and pinned.resolve() == pinned:
        node = str(pinned)
    else:
        # The generated shim runs inside the project sandbox. Its cold start
        # must select the same bundled Node as a direct project command.
        node, _ = _resolve_executable("node")
    shutil.copyfile(Path(__file__).with_name("pnpm_gateway.cjs"), gateway / "gateway.cjs")
    launcher = (f'"{node}" "%~dp0gateway.cjs" %*\n' if node else
                '>&2 echo Node executable unavailable for managed pnpm.\nexit /b 1\n')
    (gateway / "pnpm.cmd").write_text('@echo off\n' + launcher, encoding="utf8")
    stop = threading.Event()
    deadline = time.monotonic() + timeout

    def serve():
        while not stop.wait(.05):
            if gateway.resolve() != gateway:
                return
            for request in gateway.glob("*.request"):
                response = request.with_suffix(".response")
                if response.exists():
                    continue
                try:
                    args = json.loads(read_regular_file(request, 32768) or b"null")
                    if not isinstance(args, list) or not all(isinstance(x,str) for x in args):
                        raise ValueError("invalid nested pnpm request")
                    flags = install_arguments(["pnpm", *args])
                    operation = next((a for a in args if not a.startswith("-")), "")
                    if operation in {"i","install"} and flags is None:
                        raise ValueError(f"安装参数与受管锁文件或存储位置不兼容：{args}。请使用 pnpm install。")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("pnpm request deadline exceeded")
                    install_flags = set(flags or ())
                    if "--offline" in args:
                        install_flags.add("--offline")
                    if checking:
                        install_flags.add("--frozen-lockfile")
                    note = install(tree, install_flags, remaining)
                    result = {"ok":True, "install":flags is not None, "note":note}
                except Exception as exc:
                    result = {"ok":False,"note":str(exc)}
                if gateway.resolve() == gateway:
                    write_atomic_text(response, json.dumps(result,ensure_ascii=False))
    thread = threading.Thread(target=copy_context().run, args=(serve,), daemon=True)
    thread.start()
    try:
        yield {"PATH":str(gateway)+os.pathsep+os.environ.get("PATH",""),
               "FORCHAT_PNPM_TREE":str(tree),"FORCHAT_PNPM_GATEWAY":str(gateway / "gateway.cjs"),
               "FORCHAT_PNPM_RUNTIME":os.path.relpath(runtime_tree / "node_modules/.forchat-runtime", tree),
               "FORCHAT_PNPM_WAIT_MS":str(int(timeout*1000))}
    finally:
        stop.set()
        thread.join()
        if gateway.resolve() == gateway:
            shutil.rmtree(gateway,ignore_errors=True)
