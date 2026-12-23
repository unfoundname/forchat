"""image_diff：比较参考图与实现图，给出客观差异指标 + 差异热力图。"""
from __future__ import annotations

from ..isolation import resolve_path
from ..registry import tool
from ._images import image_output


@tool(
    description="比较同尺寸图片：返回差异像素比例、平均通道差，并保存红色差异热力图标记。",
    params={
        "reference": "参考图路径（基线）",
        "candidate": "待测图路径（实现）",
        "threshold": "单像素通道差阈值 0-255，默认 24（越小越严格）",
        "grid": "分区对比网格数（2-12），默认 6；用于定位布局/配色差异区域",
        "resize_candidate": "默认 false，尺寸不同时拒绝比较。仅在明确需要归一化比较时设 true，其结果不可作像素对齐验收。",
    },
)
def image_diff(reference: str, candidate: str, threshold: int = 24, grid: int = 6,
               resize_candidate: bool = False) -> str:
    try:
        from PIL import Image, ImageChops, ImageFilter
    except ImportError:
        return "错误：没有安装 Pillow，无法比较图片"

    ref_path, cand_path = resolve_path(reference), resolve_path(candidate)
    for path in (ref_path, cand_path):
        if not path.is_file():
            return f"错误：图片不存在 -> {path}"
    try:
        ref = Image.open(ref_path).convert("RGB")
        cand = Image.open(cand_path).convert("RGB")
    except OSError as exc:
        return f"错误：图片打不开：{exc}"

    resized = ref.size != cand.size
    if resized:
        if not resize_candidate:
            return (f"错误：图片尺寸不同，参考 {ref.width}x{ref.height}，"
                    f"候选 {cand.width}x{cand.height}。像素验收必须使用同尺寸图像。")
        cand = cand.resize(ref.size)

    diff = ImageChops.difference(ref, cand)
    r, g, b = diff.split()
    max_diff = ImageChops.lighter(ImageChops.lighter(r, g), b)
    try:
        limit = max(0, min(255, int(threshold)))
    except (TypeError, ValueError):
        limit = 24
    mask = max_diff.point(lambda value: 255 if value > limit else 0)
    total = ref.width * ref.height
    changed = sum(count for value, count in enumerate(mask.histogram()) if value)
    ratio = (changed / total) if total else 0.0
    mean = sum(value * count for value, count in enumerate(max_diff.histogram())) / total

    out = image_output("diff")
    red = Image.new("RGB", ref.size, (255, 0, 0))
    heat = Image.composite(red, ref, mask)
    heat.save(out)

    note = "（归一化比较：已缩放 candidate，不可作像素对齐验收）" if resized else ""
    lines = [f"差异像素 {ratio * 100:.2f}%（阈值 {limit}），平均通道差 {mean:.1f}；"
             f"reference={ref.width}x{ref.height} {note}"]

    try:
        rows = max(2, min(12, int(grid)))
    except (TypeError, ValueError):
        rows = 6
    if rows > 1 and total:
        ref_edges = ref.convert("L").filter(ImageFilter.FIND_EDGES).point(
            lambda value: 255 if value > 40 else 0)
        cand_edges = cand.convert("L").filter(ImageFilter.FIND_EDGES).point(
            lambda value: 255 if value > 40 else 0)
        edge_mask = ImageChops.difference(ref_edges, cand_edges)
        cell_w, cell_h = ref.width / rows, ref.height / rows
        regions = []
        for row in range(rows):
            for col in range(rows):
                box = (int(col * cell_w), int(row * cell_h),
                       int((col + 1) * cell_w), int((row + 1) * cell_h))
                if box[2] <= box[0] or box[3] <= box[1]:
                    continue
                cell_total = (box[2] - box[0]) * (box[3] - box[1])
                cell_changed = sum(count for value, count in
                                   enumerate(mask.crop(box).histogram()) if value)
                cell_edge = sum(count for value, count in
                                enumerate(edge_mask.crop(box).histogram()) if value)
                cell_ratio = cell_changed / cell_total
                edge_ratio = cell_edge / cell_total
                if cell_ratio > 0.12:
                    kind = "结构/布局" if edge_ratio > 0.06 else "颜色/样式"
                    regions.append((cell_ratio, row, col, kind))
        regions.sort(reverse=True)
        if regions:
            lines.append("差异最集中的区域：")
            for cell_ratio, row, col, kind in regions[:6]:
                lines.append(f"  row={row} col={col} 差异={cell_ratio * 100:.1f}% 类型={kind}")
        else:
            lines.append("分区：没有超过 12% 的差异区域")
    lines.append(f"@@IMAGE:{out.resolve()}@@")
    return "\n".join(lines)
