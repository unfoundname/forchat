"""Turn local JS check invocations into package-relative, replayable arguments."""
from __future__ import annotations

import json
import re
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .atomic_file import ordinary_project_directory, ordinary_project_file, read_regular_file
from .command_result import literal_invocations, project_argv

NPM_INSTALL = ("npm", "ci", "--no-audit", "--no-fund")
LOCKED_INSTALLS = {
    NPM_INSTALL: "package-lock.json",
    ("pnpm", "install", "--frozen-lockfile"): "pnpm-lock.yaml",
}


def locked_install(command):
    return tuple(command) in LOCKED_INSTALLS or tuple(command) == NPM_INSTALL[:2]


def install_directories(root, work, command):
    """Where a literal install may replace native libraries. This grants no execution rights."""
    for args in literal_invocations(command):
        executable = re.split(r"[/\\]", args[0])[-1].lower().removesuffix(".cmd").removesuffix(".exe")
        if executable not in {"npm", "pnpm"}:
            continue
        if {"--dry-run", "--lockfile-only", "--package-lock-only", "--help", "--version"} & set(args):
            continue
        directory, action = work, None
        i = 1
        while i < len(args):
            option, sep, value = args[i].partition("=")
            if option in {"-C", "--dir", "--prefix"}:
                if not sep:
                    i += 1
                    value = args[i] if i < len(args) else ""
                if not value or value.startswith("-") or any(c in value for c in "$*?"):
                    break
                try:
                    directory = (work / value).resolve()
                except (OSError, RuntimeError, ValueError):
                    break
            elif option in {"--global", "-g", "--"}:
                break
            elif not option.startswith("-") and action is None:
                action = option
            i += 1
        else:
            if action in {"ci", "install", "i", "add"} and directory.is_relative_to(root):
                yield directory


NODE_CHECK_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
NODE_CHECK_HINT = ("安装依赖请用 bash 或现成交付命令。检查可填写项目测试文件，或用 node scripts/test.mjs、node --test 测试文件、"
                   "node --check 单个文件（仅语法）、npm test、npm run 已声明脚本、"
                   "vitest run 文件/目录、tsc --noEmit -p 配置。npx 只解析本地入口，不下载。")
_RUNNERS = {"node_modules/typescript/bin/tsc": "tsc", "node_modules/typescript/lib/tsc.js": "tsc",
            "node_modules/vitest/vitest.mjs": "vitest"}
_TSC_SWITCHES = {"--strict", "--skipLibCheck", "--esModuleInterop", "--allowJs", "--checkJs",
                 "--forceConsistentCasingInFileNames", "--allowImportingTsExtensions",
                 "--allowSyntheticDefaultImports", "--resolveJsonModule", "--isolatedModules"}
_TSC_OPTIONS = {"--jsx", "--moduleResolution", "--module", "--target", "--lib", "--types"}
_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]*\Z")
_BLOCKED = {".worktrees", ".git", "node_modules", "forchat-input"}
_VITEST_OPTIONS = {"--environment": {"jsdom", "node", "happy-dom"},
                   "--exclude": {"**/.worktrees/**", "**/node_modules/**"}}
_PARENT_PACKAGES: ContextVar[tuple[Path, Path] | None] = ContextVar("development_parent_packages", default=None)


@contextmanager
def parent_toolchain(tree, owner):
    """The host supplies a registered pair; never derive a grant from model arguments."""
    token = _PARENT_PACKAGES.set((tree, owner))
    try:
        yield
    finally:
        _PARENT_PACKAGES.reset(token)


def parent_runner(work, entry):
    pair = _PARENT_PACKAGES.get()
    relative = Path("node_modules") / entry
    if not pair or work is None or relative.as_posix() not in _RUNNERS:
        return None
    tree, owner = pair
    if not work.is_relative_to(tree) or tree.resolve() != tree or owner.resolve() != owner:
        return None
    if ".worktrees" in work.relative_to(tree).parts or tree.parent != owner / ".worktrees":
        return None
    return ordinary_project_file(owner, relative)


def _parent_alias(work, entry):
    if work is None or not entry.startswith("../"):
        return None
    parts = Path(entry).parts
    for path, runner in _RUNNERS.items():
        named = Path(path)
        prefix = parts[:-len(named.parts)]
        if prefix and set(prefix) == {".."} and parts[-len(named.parts):] == named.parts:
            allowed = parent_runner(work, named.relative_to("node_modules"))
            if allowed and (work / entry).resolve() == allowed:
                return runner
    return None


def local_check_config(path):
    """Only check infrastructure may remain private to an implementation checkout."""
    return (path.name in ("package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock")
            or path.match("tsconfig.json") or path.match("tsconfig.*.json")
            or path.stem in ("vitest.config", "vite.config") and path.suffix in NODE_CHECK_SUFFIXES)


def _file(value):
    path = Path(value)
    return (bool(value.strip()) and value != "." and not path.anchor and not value.startswith("-")
            and ".." not in path.parts and not _BLOCKED.intersection(x.casefold() for x in path.parts)
            and not any(c in value for c in ":\\\x00\r\n*?&|<>^%!\""))


def _filters(args, *, types=False):
    files = []
    it = iter(args)
    for word in it:
        if types and word in _TSC_SWITCHES:
            continue
        if types and word in _TSC_OPTIONS:
            if not re.fullmatch(r"[\w][\w.,-]*", next(it, "")):
                return None
            continue
        if not types:
            if word in _VITEST_OPTIONS:
                if next(it, "") not in _VITEST_OPTIONS[word]:
                    return None
                continue
            if word == "--config":
                word = next(it, "")
            elif re.fullmatch(r"--reporter=(basic|default|dot|verbose)", word):
                continue
        if not _file(word) or Path(word).suffix not in NODE_CHECK_SUFFIXES:
            return None
        files.append(word)
    return (files or None) if types else files


_NODE_TEST_ISOLATION = ("--test-isolation=none", "--test-isolation=process")


def suite_inputs(args):
    """Return the versioned file inputs, or None for a non-canonical invocation."""
    if not isinstance(args, list) or not all(isinstance(v, str) for v in args):
        return None
    if args == ["test"]:
        return []
    if len(args) >= 2 and args[0] == "node" and args[1] in ("--test", "--check", *_NODE_TEST_ISOLATION):
        files = args[2:]
        if args[1] != "--test" and len(files) != 1:
            return None
        if args[1] == "--test":
            options = set()
            while files and files[0].startswith("-"):
                flag = files[0].partition("=")[0]
                if flag in options or not re.fullmatch(
                    r"--test-(?:isolation=(?:none|process)|concurrency=[1-9][0-9]*|name-pattern=[^\x00\r\n]{1,512})", files[0]
                ):
                    return None
                options.add(flag)
                files = files[1:]
        return files if files and all(_file(p) and Path(p).suffix in NODE_CHECK_SUFFIXES for p in files) else None
    if len(args) >= 3 and args[0] in ("npm", "pnpm") and args[1] == "run" and _NAME.fullmatch(args[2]):
        if len(args) == 3:
            return []
        if args[2:4] == ["test", "--"]:
            return _filters(args[4:])
    if args[:2] == ["vitest", "run"]:
        return _filters(args[2:]) if len(args) > 2 else []
    if args[:2] == ["tsc", "-p"] and len(args) == 3 and _file(args[2]):
        config = Path(args[2])
        if config.name == "tsconfig.json" or config.match("tsconfig.*.json"):
            return [args[2]]
    if args[:2] == ["tsc", "--noEmit"]:
        if len(args) == 4 and args[2] == "-p" and _file(args[3]) and Path(args[3]).suffix == ".json":
            return args[3:]
        return _filters(args[2:], types=True)
    return None


def package_manifest(work):
    path = ordinary_project_file(work, Path("package.json"))
    data = read_regular_file(path, 4 * 1024**2) if path else None
    if not data:
        raise ValueError("缺少本包的 package.json")
    doc = json.loads(data.decode("utf-8-sig"))
    if not isinstance(doc, dict):
        raise ValueError("无效的 package.json")
    return doc


def public_test_inputs(args):
    """Only signed, explicit test files. No watch, discovery, config switches or lifecycle hooks."""
    if not args or args[:2] not in (["node", "--test"], ["vitest", "run"]):
        return ()
    if any(word.startswith("-") for word in args[2:]):
        return ()
    paths = tuple(Path(name) for name in (suite_inputs(args) or ()))
    for path in paths:
        if not node_test_entry(path) or not {"tests", "__tests__"}.intersection(path.parts[:-1]):
            return ()
        if any(p.casefold() in _BLOCKED | {".screenshots", ".evidence"} for p in path.parts):
            return ()
    return paths


def compiler_probe_config(work, script, args):
    """Resolve only the original non-emitting compiler call, never a setup hook or test alias."""
    command = list(args or ())
    if len(command) == 3 and command[0] in {"npm", "pnpm"} and command[1] == "run":
        if script != Path("package.json") or not _NAME.fullmatch(command[2]):
            return None
        name = command[2]
        scripts = package_manifest(work).get("scripts")
        if not isinstance(scripts, dict) or any(prefix + name in scripts for prefix in ("pre", "post")):
            return None
        code = scripts.get(name)
        if not isinstance(code, str) or not re.fullmatch(r"tsc +--noEmit(?: +-p +[a-zA-Z0-9_./-]+\.json)?", code):
            return None
        command = code.split()
    if command[:2] != ["tsc", "--noEmit"] or len(command) not in (2, 4):
        return None
    inputs = suite_inputs(command)
    if inputs is None:
        return None
    config = Path(inputs[0] if inputs else "tsconfig.json")
    if (script not in (config, Path("package.json")) or config.anchor or ".." in config.parts
            or any(p.casefold() in _BLOCKED | {".screenshots", ".evidence"} for p in config.parts)):
        return None
    return config if ordinary_project_file(work, config) else None


def project_script(work, name):
    scripts = package_manifest(work).get("scripts")
    return scripts[name].strip() if isinstance(scripts, dict) and isinstance(scripts.get(name), str) else ""


def package_directories(root, work):
    """A workspace may hoist its packages, but never past this checkout."""
    for directory in (work, *work.parents):
        if not directory.is_relative_to(root):
            break
        yield directory
        if (directory / ".git").exists():
            break


_PACKAGE_IMPORT = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*(?:\(\s*)?|\brequire\s*\(\s*)['"](@?[\w-]+(?:/[\w.-]+)*)['"]"""
)
_BUILTINS = frozenset("""
    assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns
    domain events fs http http2 https inspector module net os path perf_hooks process punycode querystring
    readline repl stream string_decoder sys timers tls trace_events tty url util v8 vm wasi worker_threads zlib
""".split())


def imports_packages(root, inputs):
    """Scheduling hint for a split checkout before its manifest arrives, never a grant."""
    for relative in dict.fromkeys(inputs):
        path = Path(relative)
        if path.suffix not in NODE_CHECK_SUFFIXES or not (root/path).is_file():
            continue
        target = ordinary_project_file(root, path)
        raw = read_regular_file(target, 2 * 1024**2) if target else None
        if not raw:
            continue
        for match in _PACKAGE_IMPORT.finditer(raw.decode("utf-8", errors="replace")):
            if match[1].split("/")[0] not in _BUILTINS:
                return True
    return False


def package_baselines(root, work, argv):
    for directory in package_directories(root, work):
        for manifest in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "pnpm-workspace.yaml"):
            path = directory / manifest
            if path.is_file():
                yield path.relative_to(root).as_posix()
    name = "test" if argv == ["test"] else argv[2] if argv[0] in ("npm", "pnpm") else None
    if not name:
        return
    # Pin directly named scripts and configs in addition to the manifest.
    # Never interpret shell syntax while discovering those dependencies.
    command = project_script(work, name)
    for match in re.finditer(r"""(?:^|\s)(["']?)([\w./\\-]+\.(?:[cm]?[jt]sx?|json|py))\1(?=\s|$)""", command):
        relative = Path(match[2].replace("\\", "/"))
        if _file(relative.as_posix()) and (work / relative).is_file():
            yield (work / relative).relative_to(root).as_posix()


def _expand_filter(work, word):
    if not _file(word):
        return [word]
    path = Path(word)
    if not (work / path).is_dir():
        return [word]
    if not ordinary_project_directory(work, path):
        raise ValueError(f"测试目录不能经过链接 {word}")
    return discover_tests(work, path)


def node_test_entry(path):
    return path.suffix in NODE_CHECK_SUFFIXES and path.stem.endswith((".test", ".spec"))


def discover_tests(work, path=Path(".")):
    # Only explicit files enter the frozen check, never the eventual contents
    # of a directory or a different worktree reached via a link.
    tests = []
    pending = [path]
    while pending:
        relative = pending.pop()
        for entry in (work / relative).iterdir():
            child = relative / entry.name
            if (entry.name.casefold() in _BLOCKED or entry.is_symlink()
                    or getattr(entry.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                continue
            if entry.is_dir():
                pending.append(child)
            elif node_test_entry(child) and ordinary_project_file(work, child):
                tests.append(child.as_posix())
    if not tests:
        raise ValueError(f"{path} 中没有匹配的 .test 或 .spec 文件，请指定本次测试文件")
    return sorted(tests)


def _test_filters(work, args):
    expanded = []
    for index, word in enumerate(args):
        if word.startswith("-") or index and (args[index - 1] == "--config" or args[index - 1] in _VITEST_OPTIONS):
            expanded.append(word)
        else:
            expanded.extend(_expand_filter(work, word))
    return expanded


def private_runner_inputs(script, args):
    """Only explicit installed CLIs in a slice's private harness, never a shell or a download."""
    path = Path(script)
    if not isinstance(args, (tuple, list)) or not all(isinstance(a, str) for a in args):
        return None
    parts = path.parts
    if ".evidence" not in parts or "node_modules" not in parts or ".." in parts:
        return None
    prefix, runner = path.as_posix().rsplit("/node_modules/", 1) if "/node_modules/" in path.as_posix() else ("", "")
    if ".evidence" not in Path(prefix).parts:
        return None
    if runner == "vite/bin/vite.js" and len(args) == 3 and list(args[:2]) == ["build", "--config"]:
        return [args[2]] if _file(args[2]) and Path(args[2]).suffix in NODE_CHECK_SUFFIXES else None
    name = _RUNNERS.get("node_modules/" + runner)
    return suite_inputs([name, *args]) if name else None


def interpreter_request(script, args, *, local_work=None):
    """Canonicalize a direct interpreter invocation without introducing a shell."""
    if (len(args) >= 2 and args[0] in ("python", "node") and Path(script) == Path(args[1])
            and Path(script).suffix in ({".py"} if args[0] == "python" else NODE_CHECK_SUFFIXES)):
        # Some callers supply the file as script AND repeat the entire invocation
        # in args. Strip only the exact interpreter/entry pair, never test flags.
        return script, list(args[2:])
    if script.startswith(("node ", "python ")):
        script, *inline = project_argv(script)
        args = [*inline, *args]
    if script not in ("node", "python"):
        return None
    if script == "node" and args and args[0] in ("--test", "--check", "-c", *_NODE_TEST_ISOLATION):
        flag = "--check" if args[0] == "-c" else args[0]
        invocation = ["node", flag, *(a.replace("\\", "/") for a in args[1:])]
        if not suite_inputs(invocation):
            if flag == "--check":
                raise ValueError("node --check 只接受本包内的单个脚本文件")
            raise ValueError("node --test 后可选 --test-isolation=none|process、--test-concurrency=正整数、--test-name-pattern=名称模式，须列出包内具体测试文件")
        return "package.json", invocation
    if not args or args[0].startswith("-"):
        raise ValueError("临时内联代码请用 bash。签收时提供项目内可复跑的脚本路径。")
    entry = Path(args[0].replace("\\", "/")).as_posix()
    if script == "node" and (runner := _RUNNERS.get(entry) or _parent_alias(local_work, entry)):
        return runner, list(args[1:])
    if (script == "node" and not Path(entry).anchor and _file(entry.partition("/node_modules/")[0])
            and private_runner_inputs(entry, args[1:]) is not None):
        return entry, list(args[1:])
    suffixes = NODE_CHECK_SUFFIXES if script == "node" else {".py"}
    if not _file(entry) or Path(entry).suffix not in suffixes:
        raise ValueError("请指定本包内的脚本文件。依赖目录里的工具请通过包内已声明的 npm 或 pnpm 脚本执行")
    return entry, list(args[1:])


def package_request(script, args, work):
    """Recognize familiar spellings only when a fresh check scope is bound."""
    script = script.replace("\\", "/")
    script = _RUNNERS.get(script, script)
    if script.startswith(("npm ", "pnpm ", "npx ", "vitest ", "tsc ")):
        script, *inline = project_argv(script)
        args = [*inline, *args]
    args = [Path(v.replace("\\", "/")).as_posix() if v else v for v in args]
    if (Path(script).suffix in NODE_CHECK_SUFFIXES and len(args) == 3 and args[0] in ("npm", "pnpm")
            and args[1] == "run" and _NAME.fullmatch(args[2])):
        entry = project_script(work, args[2])
        if (not _file(script) or entry not in ("node " + script, "node ./" + script)
                or not ordinary_project_file(work, Path(script))):
            raise ValueError(f"脚本 {script} 与本包 scripts.{args[2]} 不匹配，包命令请用 package.json")
        return args
    if script == "package.json":
        if args[:1] in (["test"], ["run"]):
            script = "npm"
        else:
            return args
    if script == "npx":
        if args[:1] in (["tsc"], ["vitest"]):
            script, *args = args
        elif (len(args) == 2 and args[1] == "build" and _NAME.fullmatch(args[0])
              and isinstance(scripts := package_manifest(work).get("scripts"), dict)
              and scripts.get("build") == " ".join(args)):
            return ["npm", "run", "build"]
        else:
            raise ValueError("请使用本包已有的检查脚本，npx 不会临时下载工具")
    if script.endswith(".json") and args in (["tsc", "--noEmit", "-p", script], ["tsc","-p",script]):
        return args
    if script in ("npm", "pnpm"):
        if script == "npm" and args == ["test"]:
            return args
        if args[:1] == ["test"]:
            args = ["run", *args]
        if len(args) < 2 or args[0] != "run" or not _NAME.fullmatch(args[1]):
            raise ValueError(NODE_CHECK_HINT)
        if not project_script(work, args[1]):
            raise ValueError(f"本包没有声明 scripts.{args[1]}")
        if args[:3] == ["run", "test", "--"]:
            args = [*args[:3], *_test_filters(work, args[3:])]
        return [script, *args]
    if script == "tsc":
        if args == ["--noEmit"]:
            args = ["--noEmit", "-p", "tsconfig.json"]
        elif len(args) == 2 and args[0] == "--project":
            args = ["-p", args[1]]
        elif len(args) == 3:
            if args[0] in ("-p", "--project") and args[2] == "--noEmit":
                args = ["--noEmit", "-p", args[1]]
            elif args[:2] == ["--noEmit", "--project"]:
                args = ["--noEmit", "-p", args[2]]
        return ["tsc", *args]
    if script == "vitest" and args[:1] == ["run"]:
        return ["vitest", "run", *_test_filters(work, args[1:])]
    if _file(script) and (work / script).is_dir():
        if args:
            raise ValueError("按目录检查时只填目录，或用 vitest run 加上测试筛选条件")
        return ["vitest", "run", *_expand_filter(work, script)]
    return None
