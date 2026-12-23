"""Identify literal packaging calls for one Windows or POSIX project."""
import re

from ...command_result import literal_invocations


def _package_entry(argv, depth, scripts, seen):
    if not argv or depth > 12:
        return False
    exe = re.split(r"[/\\]", argv[0])[-1].lower().removesuffix(".cmd").removesuffix(".exe")
    parts = argv[1:]
    if exe in {"cmd", "powershell", "pwsh", "bash", "sh"}:
        for i, option in enumerate(parts):
            if option.lower() in {"-command", "-c", "-lc", "/c"}:
                return any(_package_entry(c, depth+1, scripts, seen) for c in literal_invocations(" ".join(parts[i+1:])))
        return False
    if exe in {"npm", "pnpm", "yarn", "bun", "npx", "corepack"}:
        i = 0
        while i < len(parts) and parts[i].startswith("-"):
            i += 2 if parts[i] in {"--filter", "--prefix", "--workspace", "-w", "--dir", "-C", "--cwd"} else 1
        parts = parts[i:]
        if exe in {"npx", "corepack"}:
            return _package_entry(parts, depth+1, scripts, seen)
        if parts and parts[0] in {"exec", "dlx"}:
            return _package_entry(parts[1:], depth+1, scripts, seen)
        run = parts and parts[0] in {"run", "run-script"}
        if run:
            parts = parts[1:]
        if not parts:
            return False
        task = parts[0].lower().split(":")
        if scripts and (run or exe != "npm" or parts[0] in {"test", "start"}) and parts[0] not in seen:
            seen.add(parts[0])
            for prefix in ("pre", "", "post"):
                body = scripts().get(prefix + parts[0])
                if isinstance(body, str) and any(_package_entry(c, depth + 1, scripts, seen)
                                                  for c in literal_invocations(body)):
                    return True
        if task[0] in {"release", "package", "pack", "dist", "make"}:
            return not set(task[1:]).intersection({"verify", "inspect", "check", "record", "manifest", "test"})
        return False
    if any(arg in ("-h", "--help", "--version") for arg in parts):
        return False
    if exe in {"electron-builder", "electron-packager", "pyinstaller"}:
        return True
    if exe in {"python", "python3", "py"} and parts[:1] == ["-m"]:
        return len(parts) > 1 and parts[1].lower() in {"pyinstaller", "build"}
    if parts and exe in {"node", "python", "python3", "py"}:
        path = parts[0].replace("\\", "/").lower()
        if exe == "node" and re.search(r"(?:^|/)node_modules/electron-builder/(?:out/cli/)?cli\.js$", path):
            return True
        script = path.rsplit("/", 1)[-1]
        return bool(re.fullmatch(r"(?:release|package|dist|pack)(?:[-_.](?:win(?:dows)?|linux|mac|desktop|x64))?\.(?:[cm]?js|py)", script))
    return bool(parts) and (exe, parts[0]) in {("dotnet", "publish"), ("cargo", "package")}


def package_invocation(command, *, scripts=None):
    """One recognizer for release ownership, diagnostics and timeout selection."""
    return any(_package_entry(argv, 0, scripts, set()) for argv in literal_invocations(command))
