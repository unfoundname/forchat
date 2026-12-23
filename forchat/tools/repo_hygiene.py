"""Repository hygiene check used by workflows before merge/release."""
from __future__ import annotations

from pathlib import Path

from .. import subproc
from ..isolation import workspace
from ..registry import tool

SENSITIVE = {".env", ".env.local", "id_rsa", "id_ed25519", "pem", "key", "p12", "pfx"}
IGNORED_PREFIXES = (".tmp/", ".recon/", ".scratch/", "projects/", "release/", "node_modules/")


@tool(
    description="检查当前 git 工作区卫生：未跟踪文件、敏感文件、diff whitespace 和生成物目录。"
                "用于 workflow 合并/发布前的 hygiene gate。",
    params={"max_untracked": "最多列出多少未跟踪文件，默认 40"},
)
def repo_hygiene(max_untracked: int = 40) -> str:
    root = workspace().resolve()
    status = subproc.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=root, timeout=30,
    )
    if status.returncode != 0:
        return "HYGIENE FAIL\n不是 git 工作区或 git status 失败：" + (status.stderr or "").strip()[:500]

    lines = [line for line in (status.stdout or "").splitlines() if line.strip()]
    untracked = [line[3:] for line in lines if line.startswith("?? ")]
    sensitive = [
        path for path in untracked
        if Path(path).name.lower() in SENSITIVE or Path(path).suffix.lower() == ".pem"
    ]
    generated = [path for path in untracked if path.replace("\\", "/").startswith(IGNORED_PREFIXES)]
    diff = subproc.run(["git", "diff", "--check"], cwd=root, timeout=30)
    whitespace = [line for line in (diff.stdout or "").splitlines() if line.strip()]

    out = [
        f"HYGIENE {'FAIL' if sensitive or whitespace else 'PASS'}",
        f"root={root}",
        f"changed={len(lines)} untracked={len(untracked)}",
    ]
    if untracked:
        out.append("untracked:")
        out.extend(f"  - {path}" for path in untracked[:max(1, int(max_untracked))])
        if len(untracked) > max_untracked:
            out.append(f"  ... 还有 {len(untracked) - max_untracked} 个")
    if generated:
        out.append("generated-looking paths: " + ", ".join(generated[:10]))
    if sensitive:
        out.append("SENSITIVE: " + ", ".join(sensitive))
    if whitespace:
        out.append("diff whitespace:")
        out.extend("  " + line for line in whitespace[:10])
    out.append("rule: generated artifacts belong in artifact/temp, not the repo")
    return "\n".join(out)
