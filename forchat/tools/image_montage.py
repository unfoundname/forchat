"""image_montage：把多张参考/实现/差异图拼成一张对照图，减少多模态图片数量。"""
from __future__ import annotations

from pathlib import Path

from ..isolation import resolve_path
from ..registry import tool
from ._images import image_output


def compose_montage(paths: list[Path], output: Path, *, columns: int = 2,
                    width: int = 960, labels: list[str] | None = None,
                    max_cell_height: int | None = None) -> None:
    """Compose approved image paths for both the visual tool and trusted checks."""
    from PIL import Image, ImageDraw, ImageFont

    items = []
    w = max(120, int(width))
    for source in paths:
        with Image.open(source) as original:
            image = original.convert("RGB")
        label = str(labels[len(items)]) if labels and len(labels) > len(items) else source.name
        scale = w / image.width
        if max_cell_height is not None:
            scale = min(scale, max_cell_height / image.height)
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        items.append((label, image.resize(size)))

    cols = max(1, min(4, int(columns)))
    rows = (len(items) + cols - 1) // cols
    cell_h = max(item[1].height for item in items) + 34
    canvas = Image.new("RGB", (w * cols, cell_h * rows), (245, 245, 245))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 18)
    except OSError:
        font = None
    for index, (label, image) in enumerate(items):
        x = (index % cols) * w
        y = (index // cols) * cell_h
        draw.rectangle((x, y, x + w, y + 32), fill=(20, 20, 20))
        draw.text((x + 8, y + 6), label[:80], fill="white", font=font)
        canvas.paste(image, (x + (w - image.width) // 2, y + 32))
    output.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output)


@tool(
    description="把多张图片拼成一张带标签的对照图（参考/实现/差异），只需一次视觉输入。",
    params={
        "paths": "图片路径数组，例如 [ref.png, impl.png, diff.png]",
        "output": "输出 PNG 路径，必须在当前工作目录内",
        "columns": "每行列数，默认 2",
        "width": "每格宽度，默认 960",
        "labels": "可选标签数组，和 paths 一一对应",
    },
)
def image_montage(paths: list[str], output: str, columns: int = 2,
                  width: int = 960, labels: list[str] | None = None) -> str:
    if not isinstance(paths, list) or not paths:
        return "错误：paths 必须是非空数组"

    root = resolve_path()
    try:
        target = image_output("montage", output=output)
    except ValueError:
        return f"错误：output 越界：{output}"

    sources = []
    for path in paths:
        source = resolve_path(str(path))
        try:
            source.relative_to(root)
        except ValueError:
            return f"错误：路径越界：{path}"
        if not source.is_file():
            return f"错误：图片不存在：{path}"
        sources.append(source)
    try:
        compose_montage(sources, target, columns=columns, width=width, labels=labels)
    except ImportError:
        return "错误：未安装 Pillow，无法拼图"
    except OSError as exc:
        return f"错误：无法生成拼图：{exc}"
    return f"对照图已生成 -> @@IMAGE:{target}@@"
