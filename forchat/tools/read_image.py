"""read_image：把本地图片变成运行时能看的多模态消息。

返回 `@@IMAGE:<path>@@`；运行时在 FORCHAT_VISION=1 时转成 image_url 消息。
用于视觉对比：reference 截图和实现截图都可以先 read_image 再看。
"""
from __future__ import annotations

from ..atomic_file import ordinary_project_file
from ..isolation import bound_workspace, host_paths_allowed, resolve_path
from ..primitives.runtime_images import IMAGE_TYPES
from ..registry import tool
from ._files import file_target


@tool(
    description="读取本地图片（PNG/JPG/WebP/GIF），返回图像标记，供视觉模型查看。",
    params={"path": "工作树内的图片路径，可直接使用截图回执的相对路径", "reference": "是否作为后续比较的固定参考图"},
)
def read_image(path: str, reference: bool = False) -> str:
    target = resolve_path(path)
    if (workspace := bound_workspace()) is not None and not host_paths_allowed():
        root = workspace.resolve()
        if not target.is_relative_to(root):
            return f"错误：图片路径越界 -> {path}"
        try:
            ordinary = target != root and ordinary_project_file(root, target.relative_to(root))
        except FileNotFoundError:
            return f"错误：图片不存在 -> {path}"
        if not ordinary:
            return f"错误：需要工作树内的普通图片文件 -> {path}"
    if not file_target(target).is_file():
        return f"错误：图片不存在 -> {path}"
    if target.suffix.lower() not in IMAGE_TYPES:
        return f"错误：不支持的图片格式 {target.suffix}"
    return f"@@IMAGE:{target.resolve()}@@" + ("@@REFERENCE_IMAGE@@" if reference else "")
