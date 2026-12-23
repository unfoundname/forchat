"""image_validate：检查素材尺寸/黑边/黑块，避免把截图下半截黑区当成 banner。"""
from __future__ import annotations

from ..isolation import resolve_path
from ..registry import tool


@tool(
    description="检查本地图片尺寸、黑边/黑块比例；素材尺寸必须与组件视口一致，"
                "黑边超过阈值直接报错。",
    params={
        "path": "图片路径",
        "expected_width": "期望宽度，0 表示不检查",
        "expected_height": "期望高度，0 表示不检查",
        "max_black_ratio": "允许的黑边/黑块比例，默认 0.30",
    },
)
def image_validate(path: str, expected_width: int = 0,
                   expected_height: int = 0,
                   max_black_ratio: float = 0.30) -> str:
    try:
        from PIL import Image
    except ImportError:
        return "错误：没有安装 Pillow，无法检查图片"
    source = resolve_path(path)
    if not source.is_file():
        candidates = []
        if source.parent.is_dir():
            candidates = sorted(p.name for p in source.parent.glob(f"*{source.suffix}"))[:8]
        hint = f"；可用：{', '.join(candidates)}" if candidates else ""
        return f"错误：图片不存在 -> {path}{hint}"
    image = Image.open(source).convert("RGB")
    width, height = image.size
    issues = []
    if expected_width and width != int(expected_width):
        issues.append(f"宽度 {width} != 期望 {expected_width}")
    if expected_height and height != int(expected_height):
        issues.append(f"高度 {height} != 期望 {expected_height}")

    black_rows = 0
    for y in range(height):
        row = image.crop((0, y, width, y + 1)).resize((1, 1)).getpixel((0, 0))
        if sum(row) / 3 < 12:
            black_rows += 1
    black_ratio = black_rows / height if height else 0
    if black_ratio > max_black_ratio:
        issues.append(f"黑边行 {black_rows}/{height} = {black_ratio:.0%} "
                      f"> {max_black_ratio:.0%}")

    if issues:
        return ("❌ 素材不合格：" + "；".join(issues)
                + f"（实际 {width}x{height}）")
    return (f"✅ 素材合格：{width}x{height}；黑边 {black_ratio:.0%}"
            if black_rows else f"✅ 素材合格：{width}x{height}；无黑边")
