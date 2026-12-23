"""image_crop：从参考截图里裁局部（图标、卡片、header），避免整页缩放丢细节。"""
from __future__ import annotations

from io import BytesIO

from ..isolation import resolve_path, visual_worktree
from ..receipt_images import publish_receipt_image
from ..registry import tool
from ._images import image_output


@tool(
    description="裁剪本地图片的一块区域并保存为 PNG，返回图像标记；"
                "用于放大参考截图里的 header/图标/视频卡片细节。",
    params={
        "path": "源图片路径",
        "x": "左上角 x",
        "y": "左上角 y",
        "width": "裁剪宽度",
        "height": "裁剪高度",
        "name": "独立调用时的默认文件名（可选）；工作流临时取证按内容哈希命名",
        "output": "可选保存路径（相对当前 worker 工作区）；工作流省略时自动保存取证图片",
    },
)
def image_crop(path: str, x: int, y: int, width: int, height: int,
               name: str = "", output: str = "") -> str:
    try:
        from PIL import Image
    except ImportError:
        return "错误：没有安装 Pillow，无法裁剪图片"
    source = resolve_path(path)
    if not source.is_file():
        return f"错误：图片不存在 -> {path}"
    try:
        box = (max(0, int(x)), max(0, int(y)),
               max(0, int(x)) + max(1, int(width)),
               max(0, int(y)) + max(1, int(height)))
        with Image.open(source) as image:
            crop = image.crop(box)
    except Exception as exc:  # noqa: BLE001
        return f"错误：裁剪失败：{exc}"
    try:
        workspace = visual_worktree()
        if workspace is not None and not output:
            with BytesIO() as png:
                crop.save(png, format="PNG")
                target = publish_receipt_image(workspace, png.getvalue())
        else:
            target = image_output("crop", name=name, output=output)
            crop.save(target)
    except (OSError, ValueError) as exc:
        return f"错误：{exc}"
    return f"裁剪 {box[2]-box[0]}x{box[3]-box[1]} -> @@IMAGE:{target.resolve()}@@"
