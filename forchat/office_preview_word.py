"""Read Word paragraphs, tables and embedded raster images from OOXML."""
from __future__ import annotations

import base64
import io
import re
import xml.etree.ElementTree as ET

from PIL import Image

from .office_preview_package import (
    OfficePackage,
    OfficePreviewError,
    PreviewText,
    attr,
    child,
    children,
    local_name,
    positive_int,
)

_DOCUMENT = "word/document.xml"
_STYLE_HEADING = re.compile(r"(?:heading|标题)\s*([1-6])", re.IGNORECASE)
_BLOCKS = 1400
_TABLE_CELLS = 1800
_RUNS = 12000
_IMAGE_LIMIT = 2 * 1024 * 1024
_IMAGE_FORMATS = {"PNG": "png", "JPEG": "jpeg", "GIF": "gif", "WEBP": "webp"}
_WRAPPERS = {"hyperlink", "ins", "sdtContent", "smartTag", "customXml", "fldSimple", "sdt"}
_ALIGN = {"left": "left", "start": "left", "center": "center", "right": "right",
          "end": "right", "both": "justify", "justify": "justify"}
_BREAKS = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "\u2011"}


def _walk(parent: ET.Element, accepted: set[str], depth: int = 0):
    for node in parent:
        name = local_name(node.tag)
        if name in accepted:
            yield node
        elif name in _WRAPPERS and depth < 12:
            yield from _walk(node, accepted, depth + 1)


def _heading(name: str, outline: ET.Element | None) -> int | None:
    if match := _STYLE_HEADING.fullmatch(name):
        return int(match[1])
    if outline is not None:
        level = positive_int(attr(outline, "val"), 9)
        if 0 <= level <= 8:
            return min(level + 1, 6)
    return None


def _toggle(node: ET.Element | None) -> bool:
    return node is not None and attr(node, "val") not in {"0", "off", "false", "none"}


def _lists(root: ET.Element | None) -> dict[str, dict[str, str]]:
    abstracts = {}
    for item in children(root, "abstractNum"):
        levels = {}
        for level in children(item, "lvl"):
            fmt = attr(child(level, "numFmt"), "val")
            if fmt and fmt != "none":
                levels[attr(level, "ilvl", "0")] = "bullet" if fmt == "bullet" else "number"
        abstracts[attr(item, "abstractNumId")] = levels
    result = {}
    for item in children(root, "num"):
        levels = abstracts.get(attr(child(item, "abstractNumId"), "val"), {})
        if levels:
            result[attr(item, "numId")] = levels
    return result


class _WordPreview:
    def __init__(self, package: OfficePackage):
        self.package = package
        self.text = PreviewText()
        self.relationships = package.relationships(_DOCUMENT)
        self.styles = {}
        for item in children(package.xml("word/styles.xml"), "style"):
            props = child(item, "pPr")
            level = _heading(attr(child(item, "name"), "val"), child(props, "outlineLvl"))
            self.styles[attr(item, "styleId")] = (level, attr(child(props, "jc"), "val"))
        self.lists = _lists(package.xml("word/numbering.xml"))
        self.blocks_left = _BLOCKS
        self.cells_left = _TABLE_CELLS
        self.runs_left = _RUNS
        self.images_left = 12
        self.image_bytes_left = 6 * 1024 * 1024

    def image(self, drawing: ET.Element) -> dict | None:
        target = None
        alt = ""
        for node in drawing.iter():
            name = local_name(node.tag)
            if name == "docPr":
                alt = attr(node, "descr") or attr(node, "title")
            elif name == "blip" and not target:
                target = self.relationships.get(attr(node, "embed"))
            elif name == "imagedata" and not target:
                target = self.relationships.get(attr(node, "id"))
        if not target or not target.startswith("word/media/"):
            return None
        limit = min(self.image_bytes_left, _IMAGE_LIMIT)
        if not self.images_left or not limit:
            self.text.truncated = True
            return None
        try:
            content = self.package.read(target, max_bytes=limit)
            if not content:
                return None
            with Image.open(io.BytesIO(content), formats=list(_IMAGE_FORMATS)) as image:
                if image.width * image.height > 16_000_000 or image.format not in _IMAGE_FORMATS:
                    self.text.truncated = True
                    return None
                fmt = _IMAGE_FORMATS[image.format]
        except (OfficePreviewError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            self.text.truncated = True
            return None
        self.images_left -= 1
        self.image_bytes_left -= len(content)
        return {
            "src": f"data:image/{fmt};base64,{base64.b64encode(content).decode('ascii')}",
            "alt": self.text.take(alt, 300),
        }

    def run(self, node: ET.Element):
        props = child(node, "rPr")
        formatting = {key: True for key, tag in (("bold", "b"), ("italic", "i"), ("underline", "u"))
                      if _toggle(child(props, tag))}
        pending = []
        for item in node:
            name = local_name(item.tag)
            if name == "t":
                pending.append(item.text or "")
            elif name in _BREAKS:
                pending.append(_BREAKS[name])
            elif name in {"drawing", "pict"}:
                if value := self.text.take("".join(pending)):
                    yield {"text": value, **formatting}
                pending.clear()
                if image := self.image(item):
                    yield {"text": "", "image": image}
        if value := self.text.take("".join(pending)):
            yield {"text": value, **formatting}

    def paragraph(self, node: ET.Element) -> dict:
        self.blocks_left -= 1
        props = child(node, "pPr")
        style_id = attr(child(props, "pStyle"), "val")
        style_level, style_align = self.styles.get(style_id, (None, ""))
        level = _heading(style_id, child(props, "outlineLvl")) or style_level
        result = {"type": "heading", "level": level} if level else {"type": "paragraph"}
        if align := _ALIGN.get(attr(child(props, "jc"), "val") or style_align):
            result["align"] = align
        number = child(props, "numPr")
        levels = self.lists.get(attr(child(number, "numId"), "val"), {})
        if style := levels.get(attr(child(number, "ilvl"), "val", "0")):
            result["list"] = style
        runs = []
        for node_run in _walk(node, {"r"}):
            for run in self.run(node_run):
                if not self.runs_left:
                    self.text.truncated = True
                    break
                self.runs_left -= 1
                runs.append(run)
            if not self.runs_left:
                break
        result["runs"] = runs
        return result

    def table(self, node: ET.Element, depth: int = 0) -> dict:
        self.blocks_left -= 1
        rows = []
        previous = {}
        for row in _walk(node, {"tr"}):
            if not self.cells_left or self.blocks_left <= 0:
                self.text.truncated = True
                break
            cells = []
            merges = {}
            column = 0
            for source in _walk(row, {"tc"}):
                if not self.cells_left or self.blocks_left <= 0:
                    self.text.truncated = True
                    break
                self.cells_left -= 1
                props = child(source, "tcPr")
                count = max(1, min(64, positive_int(attr(child(props, "gridSpan"), "val"), 1)))
                merge = child(props, "vMerge")
                existing = previous.get((column, count))
                if merge is not None and attr(merge, "val") != "restart" and existing:
                    existing["rowSpan"] = existing.get("rowSpan", 1) + 1
                    merges[(column, count)] = existing
                else:
                    blocks = []
                    for block in _walk(source, {"p", "tbl"}):
                        if self.blocks_left <= 0:
                            self.text.truncated = True
                            break
                        if local_name(block.tag) == "p":
                            blocks.append(self.paragraph(block))
                        elif depth < 8:
                            blocks.append(self.table(block, depth + 1))
                        else:
                            self.text.truncated = True
                    cell = {"blocks": blocks}
                    if count > 1:
                        cell["colSpan"] = count
                    if merge is not None:
                        merges[(column, count)] = cell
                    cells.append(cell)
                column += count
            rows.append({"cells": cells})
            previous = merges
        return {"type": "table", "rows": rows}


def preview_word(package: OfficePackage) -> dict:
    body = child(package.xml(_DOCUMENT), "body")
    if body is None:
        raise OfficePreviewError("Word 文件缺少正文")
    state = _WordPreview(package)
    blocks = []
    for node in _walk(body, {"p", "tbl"}):
        if state.blocks_left <= 0:
            state.text.truncated = True
            break
        blocks.append(state.paragraph(node) if local_name(node.tag) == "p" else state.table(node))
    return {"kind": "docx", "blocks": blocks, "truncated": state.text.truncated}
