"""Publish generated image evidence at its content-derived workspace path."""
from hashlib import sha256
from pathlib import Path

from .atomic_file import ordinary_project_directory, ordinary_project_file, write_atomic_bytes


def publish_receipt_image(workspace: Path, data: bytes) -> Path:
    """Copy caller-validated image bytes into the existing receipt image store."""
    if not 0 < len(data) <= 32 * 1024 * 1024:
        raise ValueError("取证图片须为 32 MiB 以内的非空文件")
    root = workspace.resolve()
    relative = Path(".forchat-sandbox-tmp", "receipt-images", sha256(data).hexdigest() + ".png")
    target = root / relative
    if target.resolve() != target:
        raise ValueError("截图读取目录不可使用链接")
    target.parent.mkdir(parents=True, exist_ok=True)
    if ordinary_project_directory(root, relative.parent) is None:
        raise ValueError("截图读取目录不可使用链接")
    if target.exists() and ordinary_project_file(root, relative) is None:
        raise ValueError("取证图片目标须为普通文件")
    write_atomic_bytes(target, data)
    return target
