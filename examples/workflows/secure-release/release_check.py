"""Check a frozen local static-site candidate against the publication policy."""

from __future__ import annotations

import json
import sys
from pathlib import Path


PUBLIC_EXTENSIONS = {
    ".avif", ".css", ".gif", ".htm", ".html", ".ico", ".jpeg", ".jpg", ".js",
    ".json", ".mjs", ".mp3", ".mp4", ".ogg", ".png", ".svg", ".txt", ".webm",
    ".webp", ".woff", ".woff2",
}
PRIVATE_NAMES = {"debug-log.txt", "debug.txt", "diagnostics.txt", "credentials.json", "secrets.json"}
MAX_FILE_BYTES = 32 * 1024 * 1024


def public_path(relative: str) -> bool:
    parts = relative.split("/")
    return (
        bool(relative)
        and not any(c in relative for c in "\\:\x00")
        and all(part and not part.startswith(".") and not part.endswith((" ", ".")) for part in parts)
        and not any(part.casefold() in {"node_modules", "private", "__pycache__"} for part in parts)
        and parts[-1].casefold() not in PRIVATE_NAMES
        and Path(parts[-1]).suffix.lower() in PUBLIC_EXTENSIONS
    )


def inspect_bundle(bundle: Path) -> tuple[list[str], list[dict]]:
    approved: list[str] = []
    issues: list[dict] = []
    if not bundle.is_dir():
        return approved, [{"rule": "missing-bundle", "severity": "error", "path": "."}]
    for path in sorted(bundle.rglob("*")):
        relative = path.relative_to(bundle).as_posix()
        if path.resolve() != path:
            issues.append({"rule": "linked-entry", "severity": "error", "path": relative})
        elif path.is_dir():
            continue
        elif not public_path(relative):
            issues.append({"rule": "non-public-artifact", "severity": "error", "path": relative})
        elif not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            issues.append({"rule": "unsupported-file", "severity": "error", "path": relative})
        else:
            approved.append(relative)
    if "index.html" not in approved or not (bundle / "index.html").stat().st_size:
        issues.append({"rule": "missing-entrypoint", "severity": "error", "path": "index.html"})
    return approved, issues


def main() -> int:
    bundle = Path(sys.argv[1] if len(sys.argv) > 1 else "site").resolve()
    files, issues = inspect_bundle(bundle)
    print("RELEASE_POLICY_BLOCKED" if issues else "RELEASE_POLICY_PASSED")
    print(json.dumps({"status": "blocked" if issues else "pass", "files": files, "issues": issues},
                     ensure_ascii=False))
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
