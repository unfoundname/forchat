"""Read worksheet cells and cached values from an XLSX workbook."""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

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

_WORKBOOK = "xl/workbook.xml"
_SHEETS = 32
_ROWS = 250
_COLUMNS = 64
_CELLS = 24_000
_MERGES = 250
_REFERENCE = re.compile(r"\$?([A-Z]{1,3})\$?([1-9][0-9]{0,6})")
_FORMAT_DECORATIONS = re.compile(r'"[^"]*"|\\.|_.|\*.|\[(?![hms]+\])[^\]]+\]', re.I)
_BUILTIN_FORMATS = {
    9: "0%", 10: "0.00%", 14: "m/d/yy", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy",
    18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss",
    22: "m/d/yy h:mm", 45: "mm:ss", 46: "[h]:mm:ss", 47: "mmss.0",
}
_EXCEL_DATE_FORMATS = {*range(27, 37), *range(50, 59)}


def _coordinate(value: str) -> tuple[int, int] | None:
    if not (match := _REFERENCE.fullmatch(value)):
        return None
    column = 0
    for char in match[1]:
        column = column * 26 + ord(char) - 64
    row = int(match[2])
    return (row, column) if row <= 1_048_576 and column <= 16_384 else None


def _rich_text(node: ET.Element | None) -> str:
    if node is None:
        return ""
    # Include one extra character so PreviewText can record a capped value.
    remaining = 8193
    parts = []
    for entry in node:
        if not remaining:
            break
        tag = local_name(entry.tag)
        pieces = (entry,) if tag == "t" else children(entry, "t") if tag == "r" else ()
        for text in pieces:
            piece = (text.text or "")[:remaining]
            parts.append(piece)
            remaining -= len(piece)
            if not remaining:
                break
    return "".join(parts)


def _formats(root: ET.Element | None) -> list[str]:
    custom = {attr(fmt, "numFmtId"): attr(fmt, "formatCode")
              for fmt in children(child(root, "numFmts"), "numFmt")}
    formats = []
    for cell in children(child(root, "cellXfs"), "xf"):
        key = attr(cell, "numFmtId")
        number = positive_int(key)
        formats.append(custom.get(key, _BUILTIN_FORMATS.get(number, "m/d/yy" if number in _EXCEL_DATE_FORMATS else "")))
    return formats


def _serial_date(value: float, code: str, epoch_1904: bool) -> str | None:
    code = _FORMAT_DECORATIONS.sub("", code.split(";", 1)[0]).lower()
    has_time = bool(re.search(r"[hs]", code))
    has_date = bool(re.search(r"[yd]", code)) or "m" in code and not has_time
    if not has_date and not has_time:
        return None
    if not math.isfinite(value) or value < 0 or value > 3_000_000:
        return None

    if has_time and (match := re.search(r"\[([hms])+\]", code)):
        hours, seconds = divmod(round(value * 86400), 3600)
        minutes, seconds = divmod(seconds, 60)
        if match[1] == "m":
            return f"{hours * 60 + minutes}:{seconds:02d}"
        if match[1] == "s":
            return str(round(value * 86400))
        return f"{hours}:{minutes:02d}:{seconds:02d}"

    day = int(value)
    is_fake_leap_day = not epoch_1904 and day == 60
    if is_fake_leap_day:
        date = "1900-02-29"
        point = datetime(1900, 2, 28) + timedelta(days=value - day)
    else:
        epoch = datetime(1904, 1, 1) if epoch_1904 else datetime(1899, 12, 30 if day >= 60 else 31)
        try:
            point = epoch + timedelta(days=value)
        except OverflowError:
            return None
        date = point.date().isoformat()
    clock = point.time().isoformat(timespec="seconds")
    if has_date:
        return date + (f" {clock}" if has_time else "")
    return clock


def _number_display(value: float, code: str, epoch_1904: bool) -> tuple[str, str | None]:
    if date := _serial_date(value, code, epoch_1904):
        return "date", date
    pattern = _FORMAT_DECORATIONS.sub("", code.split(";", 1)[0])
    if "%" in pattern and abs(value) < 1e100:
        decimals = re.search(r"\.(0+)", pattern)
        precision = min(len(decimals[1]), 8) if decimals else 0
        return "number", format(value, f".{precision}%")
    if 2 <= len(pattern) <= 12 and not pattern.strip("0") and value.is_integer() and abs(value) < 1e12:
        return "number", f"{int(value):0{len(pattern)}d}"
    return "number", None


class _WorkbookPreview:
    def __init__(self, package: OfficePackage, workbook: ET.Element):
        self.package = package
        self.text = PreviewText()
        self.epoch_1904 = attr(child(workbook, "workbookPr"), "date1904") in {"1", "true"}
        self.formats = _formats(package.xml("xl/styles.xml"))
        self.shared = list(children(package.xml("xl/sharedStrings.xml"), "si"))
        self.cells_left = _CELLS

    def value(self, node: ET.Element) -> dict:
        format_id = positive_int(attr(node, "s"), -1)
        code = self.formats[format_id] if 0 <= format_id < len(self.formats) else ""
        value_type = attr(node, "t")
        source = child(node, "v")
        raw = source.text if source is not None else None
        if value_type == "s":
            index = positive_int(raw or "", -1)
            value = _rich_text(self.shared[index]) if 0 <= index < len(self.shared) else ""
            record = {"type": "text", "value": self.text.take(value)}
        elif value_type == "inlineStr":
            record = {"type": "text", "value": self.text.take(_rich_text(child(node, "is")))}
        elif raw is None:
            record = {"type": "blank", "value": None}
        elif value_type == "b":
            enabled = raw.lower() in {"1", "true"}
            record = {"type": "boolean", "value": enabled, "display": "TRUE" if enabled else "FALSE"}
        elif value_type in {"e", "str", "d"}:
            record = {"type": {"e": "error", "str": "text", "d": "date"}[value_type],
                      "value": self.text.take(raw)}
        else:
            record = self.number(raw, code)
        formula = child(node, "f")
        if formula is not None and formula.text:
            record["formula"] = self.text.take("=" + formula.text, 2048)
            if record["type"] == "blank":
                record["display"] = record["formula"]
        return record

    def number(self, raw: str, code: str) -> dict:
        try:
            value = float(raw) if len(raw) <= 64 else math.nan
        except (ValueError, OverflowError):
            value = math.nan
        if not math.isfinite(value):
            return {"type": "text", "value": self.text.take(raw)}
        kind, display = _number_display(value, code, self.epoch_1904)
        if kind == "date":
            return {"type": "date", "value": display}
        result = {"type": kind, "value": int(value) if value.is_integer() and abs(value) < 2**53 else value}
        if display is not None:
            result["display"] = display
        return result

    def sheet(self, label: str, root: ET.Element) -> dict:
        rows = {}
        row_count = column_count = 0
        row_number = 0
        truncated = False
        for row in children(child(root, "sheetData"), "row"):
            row_number = positive_int(attr(row, "r")) or row_number + 1
            if row_number > _ROWS or not self.cells_left or not self.text.remaining:
                truncated = True
                break
            row_count = max(row_count, row_number)
            column = 0
            entries = rows.setdefault(row_number, {})
            for cell in children(row, "c"):
                reference = _coordinate(attr(cell, "r"))
                column = reference[1] if reference else column + 1
                if column > _COLUMNS:
                    truncated = True
                    continue
                if not self.cells_left or not self.text.remaining:
                    truncated = True
                    break
                record = self.value(cell)
                column_count = max(column_count, column)
                if record["type"] != "blank" or "formula" in record:
                    self.cells_left -= 1
                    entries[column] = {"column": column, **record}

        merges, clipped = _merges(root)
        if merges:
            row_count = max(row_count, max(merge["endRow"] for merge in merges))
            column_count = max(column_count, max(merge["endColumn"] for merge in merges))
        return {
            "name": self.text.take(label, 240), "rowCount": row_count, "columnCount": column_count,
            "rows": [{"index": number, "cells": [cells[key] for key in sorted(cells)]}
                     for number, cells in sorted(rows.items()) if cells],
            "merges": merges, "truncated": truncated or clipped,
        }


def _merges(root: ET.Element) -> tuple[list[dict], bool]:
    result = []
    truncated = False
    for node in children(child(root, "mergeCells"), "mergeCell"):
        start, _, end = attr(node, "ref").partition(":")
        a, b = _coordinate(start), _coordinate(end)
        if not a or not b or a[0] > b[0] or a[1] > b[1]:
            continue
        if len(result) >= _MERGES:
            truncated = True
            break
        if a[0] > _ROWS or a[1] > _COLUMNS:
            truncated = True
            continue
        if b[0] > _ROWS or b[1] > _COLUMNS:
            truncated = True
        result.append({
            "startRow": a[0], "startColumn": a[1],
            "endRow": min(b[0], _ROWS), "endColumn": min(b[1], _COLUMNS),
        })
    return result, truncated


def preview_excel(package: OfficePackage) -> dict:
    workbook = package.xml(_WORKBOOK)
    if workbook is None:
        raise OfficePreviewError("Excel 文件缺少工作簿")
    relationships = package.relationships(_WORKBOOK)
    state = _WorkbookPreview(package, workbook)
    sheets = []
    truncated = False
    for sheet in children(child(workbook, "sheets"), "sheet"):
        target = relationships.get(attr(sheet, "id"))
        if not target or not target.startswith("xl/"):
            continue
        if len(sheets) >= _SHEETS:
            truncated = True
            break
        root = package.xml(target)
        if root is not None and local_name(root.tag) == "worksheet":
            sheets.append(state.sheet(attr(sheet, "name", f"工作表 {len(sheets) + 1}"), root))
    if not sheets:
        raise OfficePreviewError("Excel 文件没有可读的工作表")
    return {"kind": "xlsx", "sheets": sheets,
            "truncated": truncated or state.text.truncated or any(sheet["truncated"] for sheet in sheets)}
