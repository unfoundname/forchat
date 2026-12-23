"""Identify isolated test entries outside a committed production package.

Use positive file boundaries only. Unknown layouts and ambiguous consumers
retain the full Git tree in the existing delivery signature.
"""

import json
import posixpath
import re
from pathlib import Path

from ...node_check_entries import locked_install, node_test_entry
from ...worktree import git_at


def isolated_test_path(name):
    return name.startswith("tests/") and node_test_entry(Path(name))


def verifier_entry(name, checks):
    """Only existing standalone JS check entries may be separately compared."""
    return name in checks and bool(
        re.fullmatch(r"(?:tests/[\w./-]+|scripts/verify(?:[.-][\w-]+)*)\.[mc]?js", name)
    )


def _source(root, revision, name):
    data = git_at(root, "cat-file", "blob", f"{revision}:{name}", timeout=10)
    if data.returncode or len(data.stdout) > 262144 or "\ufffd" in data.stdout:
        raise ValueError("unreadable build configuration")
    return data.stdout


def _yaml_files(body):
    # Only a flat files list can establish an exclusion. Unknown selection,
    # inheritance, packaging hooks and extra resources stay in the full key.
    files = []
    active = seen = False
    for line in body.splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if re.search(
            r"(?i)^(extends|extraResources|extraFiles|before\w+|after\w+|directories\.app|app)\s*:", value
        ):
            return []
        if value.startswith("files:"):
            if seen or value != "files:" or value != line.rstrip():
                return []
            active = seen = True
        elif active and line[0].isspace():
            if not value.startswith("- "):
                return []
            files.append(value[2:].strip().strip("'\""))
        else:
            active = False
    return files


def _packaged_files(root, revision, manifest, paths):
    configs = [p for p in paths if p.startswith("electron-builder.")]
    if configs:
        if len(configs) != 1 or "build" in manifest:
            return []
        if configs[0] not in {"electron-builder.yml", "electron-builder.yaml", "electron-builder.json"}:
            return []
        raw = _source(root, revision, configs[0])
        if not configs[0].endswith(".json"):
            return _yaml_files(raw)
        config = json.loads(raw)
    else:
        config = manifest.get("build")
    if not isinstance(config, dict) or set(config) & {"extends", "extraResources", "extraFiles"}:
        return []
    if not isinstance(config.get("files"), list):
        return []
    for key, value in config.items():
        if key.startswith(("after", "before")) or (
            key != "files" and re.search(r'"(?:files|extraFiles|extraResources|app)"\s*:', json.dumps(value))
        ):
            return []
    return config["files"]


def _only_compiled_files(files):
    if not files or not all(isinstance(v, str) and v for v in files):
        return False
    positive = [v for v in files if not v.startswith("!")]
    return (
        bool(positive)
        and all(
            v == "package.json" or re.fullmatch(r"(dist|out|build)(/[\w.*-]+)*", v) and ".." not in v
            for v in positive
        )
        and any(v != "package.json" for v in positive)
    )


def _typed_inputs(root, revision, paths, *, javascript_only):
    for path in paths:
        if not re.fullmatch(r"tsconfig(?:\.[^/]+)?\.json", path):
            continue
        config = json.loads(_source(root, revision, path))
        if not isinstance(config, dict) or "extends" in config:
            return False
        if any(i.get("path", "").startswith("tests") for i in config.get("references", ())):
            return False
        options = config.get("compilerOptions", {})
        if (
            javascript_only
            and options.get("noEmit") is True
            and not options.get("allowJs")
            and not options.get("checkJs")
            and not config.get("files")
        ):
            # A no-emit TS project without JS cannot emit these standalone JS probes.
            continue
        if "tests" in config.get("exclude", []):
            if not any("tests" in p for p in config.get("files", [])):
                continue
        if not {"include", "files"}.intersection(config):
            return False
        if any(
            not p.startswith("src/") or ".." in p for key in ("include", "files") for p in config.get(key, [])
        ):
            return False
    return True


def _consumes_tests(root, revision, *, payload=False):
    # Grep the same immutable revision as ls-tree. Read no code from the live
    # worktree. Also inspect helper scripts and application imports.
    pattern = (
        r"""(^|[^[:alnum:]_])(tests[/\\'"]|test[.][mc]?[jt]s|[.](test|spec)[.][cm]?[jt]s|"""
        r"""node +--test|vitest|npm +(run +)?test|pnpm +(run +)?test|"""
        r"""(glob|globSync|require.context|copySync|cpSync|copytree) *\(|"""
        r"""[.][.]/[*]|['"][*][*]/|run-tests[.]|verify[-./][a-zA-Z0-9_./-]*[.]?[cm]?js|"""
        r"""[/\\](verify([.-][[:alnum:]_-]+)*|run-tests|test)['"`]|"""
        r"""(npm|pnpm|yarn) +((run|run-script) +)?verify([^[:alnum:]_-]|$)|--allowJs)"""
    )
    result = git_at(
        root,
        "grep",
        "--no-textconv",
        "-I",
        "-iE",
        "--no-color",
        "--no-line-number",
        "--no-heading",
        pattern,
        revision,
        "--",
        "*.ts",
        "*.tsx",
        "*.js",
        "*.jsx",
        "*.mjs",
        "*.cjs",
        "*.mts",
        "*.cts",
        "*.html",
        "*.vue",
        "*.svelte",
        "*.py",
        "*.nsi",
        ":!tests",
        ":!vitest.config.*",
        ":!scripts/test.mjs",
        ":!scripts/run-tests.*",
        *([":!scripts/test-*", ":!scripts/verify-release.*"] if payload else
          [":!scripts/verify-*.js", ":!scripts/verify-*.mjs", ":!scripts/verify/**"]),
        timeout=12,
    )
    if result.returncode:
        return result.returncode != 1
    if not result.stdout or "\ufffd" in result.stdout:
        return True
    for row in result.stdout.splitlines():
        _, sep, item = row.partition(":")
        path, colon, source = item.partition(":")
        if not sep or not colon:
            return True
        if payload and re.fullmatch(
            r"""\s*import\s*\{[\w,\s]+\}\s*from\s*['"]\./verify-[\w-]+\.[cm]?js['"];?\s*""", source
        ):
            # For verified payloads these helpers are themselves scanned above.
            continue
        if source.strip().startswith(("//", "* ")) or re.fullmatch(
            r"\s*/\*[^*]*(?:\*(?!/)[^*]*)*\*/\s*", source
        ):
            continue
        # A Markdown bullet quoting a command in a release note is inert.
        # Generic .push('npm run ...') can enqueue commands for execution.
        if re.fullmatch(
            r"""\s*\w+\.push\(['"][-*] [^'"\\`]+`(?:npm|pnpm|yarn) run verify(?::[\w-]+)?`[^'"\\`]+['"]\);?\s*""",
            source,
        ):
            continue
        if re.fullmatch(
            r"""\s*[\]\w.]*\.filter\(\(?\w+\)?\s*=>\s*!\w+\.endsWith\(['"]\.(?:test|spec)\.[mc]?[jt]sx?['"]\)\);?\s*""",
            source,
        ):
            continue
        match = re.fullmatch(
            r"""[^;()]*import\.meta\.glob\(['"]([^'"]+)['"](?:,\s*\{[^()]*\})?\)[^();]*;?\s*""", source
        )
        if match and path.startswith("src/") and match[1].startswith("."):
            local = re.sub(r"\{[\w-]+(?:,[\w-]+)+\}", "choice", match[1])
            relative = posixpath.normpath(posixpath.join(posixpath.dirname(path), local))
            if relative.startswith("src/") and not re.search(r"[{}!]", posixpath.dirname(local)):
                continue
        return True
    return False


def payload_scripts(root, revision):
    scripts = json.loads(_source(root, revision, "package.json"))["scripts"]
    for name in ("build", "release", "verify:release"):
        if any(prefix+name in scripts for prefix in ("pre", "post")):
            return False
        if not re.fullmatch(r"node scripts/[\w.-]+\.[mc]?js", scripts.get(name, "")):
            return False
    return not _consumes_tests(root, revision, payload=True)


def plain_install(root, revision, argv):
    """An installation receipt cannot stand in for running arbitrary local hooks."""
    if not locked_install(argv) or argv[0] != "npm":
        return False
    try:
        pkg = json.loads(_source(root, revision, "package.json"))
        scripts = pkg.get("scripts", {})
        hooks = {
            "preinstall",
            "install",
            "postinstall",
            "prepublish",
            "preprepare",
            "prepare",
            "postprepare",
            "dependencies",
            "predependencies",
            "postdependencies",
        }
        if "workspaces" in pkg or not isinstance(scripts, dict) or hooks.intersection(scripts):
            return False
        deps = ("dependencies", "optionalDependencies", "devDependencies")
        return not any(
            str(v).startswith(("file:", "link:", ".", "/")) for k in deps for v in pkg.get(k, {}).values()
        )
    except (AttributeError, ValueError, TypeError, RecursionError):
        return False


def isolated_package_tests(root, revision, argv, paths, *, javascript_only=False):
    """Only supported production scripts with a restricted packaged file set qualify."""
    if locked_install(argv):
        return (
            "package-lock.json" in paths and "binding.gyp" not in paths and plain_install(root, revision, argv)
        )
    if len(argv) != 3 or argv[0] not in {"npm", "pnpm"} or argv[1] != "run":
        return False
    name = argv[2]
    if not re.fullmatch(r"(?:build|dist|package|pack|release)(?::[\w-]+)?", name):
        return False
    try:
        package = json.loads(_source(root, revision, "package.json"))
        scripts = package["scripts"]
        if not isinstance(scripts, dict) or not scripts.get(name) or "workspaces" in package:
            return False
        for key, script in scripts.items():
            if key in ("test", "verify") or key.startswith(("test:", "verify:")):
                continue
            if not isinstance(script, str) or re.search(
                r"(?i)\b(tests?|vitest|jest|verify)\b|--config\b|--allowJs|\*\*/", script
            ):
                return False
        return (
            _only_compiled_files(_packaged_files(root, revision, package, paths))
            and _typed_inputs(root, revision, paths, javascript_only=javascript_only)
            and not _consumes_tests(root, revision)
        )
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return False


def record_stage(root, revision, argv):
    """Recognize only an existing final record step in a plain, frozen npm chain."""
    if len(argv) != 3 or tuple(argv[:2]) != ("npm", "run"):
        return None
    name = argv[2]
    pkg = json.loads(_source(root, revision, "package.json"))
    scripts = pkg["scripts"]
    if "workspaces" in pkg or any(prefix + name in scripts for prefix in ("pre", "post")):
        return None
    # No shell interpolation, flags, conditional alternatives or skipped checks.
    # The entire chain is part of the approved entry. Never guess a sibling file.
    match = re.fullmatch(
        r"(?:node +scripts/build\.[cm]?js *&& *)?"
        r"node +scripts/(?:package|dist)\.[cm]?js *&& *"
        r"node +(scripts/(?:release[-.])?(?:record|manifest)\.[cm]?js)",
        scripts[name],
    )
    return ("node", match[1]) if match else None
