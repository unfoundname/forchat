"""Render read-only DOCX and XLSX preview data from authorized artifact bytes."""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import PurePath

from .office_preview_excel import preview_excel
from .office_preview_package import MAX_OFFICE_INPUT, OfficePackage, OfficePreviewError
from .office_preview_word import preview_word

__all__ = ["MAX_OFFICE_INPUT", "OfficePreviewError", "office_preview"]


def office_preview(name: str, data: bytes) -> dict:
    suffix = PurePath(name).suffix.lower()
    renderer = {".docx": preview_word, ".xlsx": preview_excel}.get(suffix)
    if renderer is None:
        raise OfficePreviewError("此预览支持 .docx 和 .xlsx 文件")
    try:
        with OfficePackage(data) as package:
            return renderer(package)
    except OfficePreviewError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, zlib.error, struct.error, RuntimeError, LookupError, ValueError) as error:
        raise OfficePreviewError("Office 文件内容无法读取") from error
