"""Entry point for the packaged ForChat Python sidecar."""
from __future__ import annotations

import argparse
import runpy
import sys
from pathlib import Path


def main() -> None:
    # The frozen interpreter can ignore PYTHONIOENCODING. Every ForChat pipe
    # (model, worker, plugin and desktop) speaks UTF-8 regardless of the OS locale.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=int, default=0)
    parser.add_argument("--check-tools", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--plugin-child", metavar="DIR")
    parser.add_argument("--stream-child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--sandbox-appcontainer", action="store_true")
    parser.add_argument("--sandbox-acl", action="store_true")
    args, rest = parser.parse_known_args()
    if args.check_tools:
        import json

        from forchat.registry import load_tools, names

        load_tools()
        print(json.dumps(names()))
        return
    if not args.serve and rest == ["-m", "forchat.worker_proc"]:
        from forchat.worker_proc import main as worker_main

        raise SystemExit(worker_main())
    if args.stream_child:
        from forchat.stream_exec import child_main

        raise SystemExit(child_main())
    if args.sandbox_appcontainer:
        from forchat.sandbox_appcontainer import main as sandbox_main
        sys.argv = [sys.argv[0], *rest]
        raise SystemExit(sandbox_main())
    if args.sandbox_acl:
        from forchat.sandbox_win import main as sandbox_main
        sys.argv = [sys.argv[0], *rest]
        raise SystemExit(sandbox_main())
    if args.plugin_child:
        from forchat.plugin_child import main as child_main
        sys.argv = [sys.argv[0], args.plugin_child]
        raise SystemExit(child_main())
    if not args.serve and rest and rest[0].endswith(".py"):
        script = Path(rest[0])
        if not script.is_file():
            raise SystemExit(f"mcp server script not found: {script}")
        sys.argv = [str(script), *rest[1:]]
        runpy.run_path(str(script), run_name="__main__")
        return
    if not args.serve:
        raise SystemExit("sidecar requires --serve <port>")
    from forchat.mcp_bridge import connect_from_config
    from forchat.server import serve

    connect_from_config()
    serve(port=args.serve)


if __name__ == "__main__":
    main()
