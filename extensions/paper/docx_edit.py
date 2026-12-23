"""Edit selected DOCX text nodes with version-bound recovery copies."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from io import BytesIO
from pathlib import Path

from forchat.atomic_file import write_atomic_bytes
from forchat.tools._locks import LockTimeout, path_lock

WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def text_sections(container):
    # Break at links and other inline objects. Their contents can be edited
    # within the object, while a replacement may not span its boundary.
    nodes = []
    for child in container:
        if child.tag == WORD + "pPr":
            continue
        if child.tag == WORD + "r":
            for item in child:
                if item.tag == WORD + "t":
                    if item.text:
                        nodes.append(item)
                elif item.tag != WORD + "rPr":
                    if nodes:
                        yield nodes
                        nodes = []
            continue
        if nodes:
            yield nodes
            nodes = []
        if child.tag == WORD + "hyperlink":
            yield from text_sections(child)
    if nodes:
        yield nodes


def common_prefix(left: str, right: str) -> int:
    return next((index for index, (a, b) in enumerate(zip(left, right)) if a != b),
                min(len(left), len(right)))


def replace_span(nodes, position: int, old: str, new: str) -> None:
    prefix = common_prefix(old, new)
    suffix = common_prefix(old[prefix:][::-1], new[prefix:][::-1])
    left, right = position + prefix, position + len(old) - suffix
    change = new[prefix:len(new) - suffix]
    offset = 0
    for node in nodes:
        text = node.text or ""
        end = offset + len(text)
        insertion = left == right and offset <= left <= end
        if insertion or (left < end and right > offset):
            start, stop = max(0, left - offset), min(len(text), right - offset)
            node.text = text[:start] + change + text[stop:]
            if node.text != node.text.strip():
                node.set(SPACE, "preserve")
            change = ""
            if right <= end:
                break
        offset = end


def document_paragraphs(container):
    yield from container.paragraphs
    seen_cells = set()
    for table in container.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell._tc not in seen_cells:
                    seen_cells.add(cell._tc)
                    yield from document_paragraphs(cell)


def apply_edit(doc, old: str, new: str, index: int | None, replace_all: bool) -> dict:
    if index is not None and not 0 <= index < len(doc.paragraphs):
        return {"code": "paragraph_unavailable", "error": "paragraph_index is absent from the current outline"}
    selected = [doc.paragraphs[index]] if index is not None else document_paragraphs(doc)
    pattern = re.compile(re.escape(old))
    matches = []
    for paragraph in selected:
        sections = []
        for nodes in text_sections(paragraph._p):
            found = list(pattern.finditer("".join(node.text for node in nodes)))
            if found:
                sections.append((nodes, found))
        if sum(len(found) for _, found in sections) < paragraph.text.count(old):
            return {"code": "unsupported_content", "error": "matching text spans an inline object or field boundary"}
        matches.extend(sections)
    count = sum(len(found) for _, found in matches)
    if count > 1 and not replace_all:
        return {"code": "ambiguous_match", "error": "provide paragraph_index or a longer exact match", "matches": count}
    if old == new:
        count = 0
    if count:
        for nodes, found in matches:
            for match in reversed(found):
                replace_span(nodes, match.start(), old, new)
    return {"replacements": count}


def backup_original(path: Path, content: bytes, digest: str) -> Path:
    backup = path.with_suffix(path.suffix + ".bak")
    for target in (backup, backup.with_suffix(f".bak.{digest}")):
        if target.is_symlink():
            raise OSError(f"backup path is a symbolic link: {target}")
        if not target.exists():
            write_atomic_bytes(target, content)
            return target
        if target.read_bytes() == content:
            return target
    raise OSError("existing versioned backup has unexpected content")


def pack_document(original: bytes, part) -> bytes:
    output = BytesIO()
    name = str(part.partname).lstrip("/")
    body = part.blob
    with zipfile.ZipFile(BytesIO(original)) as source, zipfile.ZipFile(output, "w") as target:
        target.comment = source.comment
        for entry in source.infolist():
            data = body if entry.filename == name else source.read(entry)
            target.writestr(entry, data)
    return output.getvalue()


def replace_docx_text(args: dict) -> str:
    result = edit_document(args)
    return json.dumps(result, ensure_ascii=False)


def edit_document(args: dict) -> dict:
    path = Path(str(args.get("path") or "")).expanduser().resolve()
    old, new = args.get("old"), args.get("new")
    index, pin = args.get("paragraph_index"), args.get("expected_sha256", "")
    replace_all = args.get("replace_all", False)
    if not path.is_file() or path.suffix.lower() != ".docx":
        return {"error": "path must be an existing .docx"}
    if not isinstance(old, str) or not old or not isinstance(new, str):
        return {"error": "old must be non-empty and new must be a string"}
    if index is not None and type(index) is not int:
        return {"error": "paragraph_index must be an integer"}
    if type(replace_all) is not bool or not isinstance(pin, str):
        return {"error": "replace_all must be a boolean and expected_sha256 a string"}
    if any(ord(char) < 32 for char in new):
        return {"code": "unsupported_content", "error": "replacement must be plain inline text"}
    try:
        from docx import Document
    except ImportError:
        return {"error": "python-docx not installed"}
    try:
        with path_lock(path):
            original = path.read_bytes()
            digest = hashlib.sha256(original).hexdigest()
            if pin and pin != digest:
                return {"code": "stale_document", "error": "document changed since the outline was read", "sha256": digest}
            doc = Document(BytesIO(original))
            result = apply_edit(doc, old, new, index, replace_all)
            if "error" in result:
                return result
            result.update(path=str(path), backup=None, sha256=digest)
            if result["replacements"]:
                candidate = pack_document(original, doc.part)
                if path.read_bytes() != original:
                    return {"code": "stale_document", "error": "document changed while preparing the edit"}
                backup = backup_original(path, original, digest)
                write_atomic_bytes(path, candidate)
                result.update(backup=str(backup), sha256=hashlib.sha256(candidate).hexdigest())
            return result
    except (OSError, LockTimeout) as exc:
        return {"code": "document_io_failed", "error": str(exc)}
    except Exception as exc:  # third-party parser and invalid XML are document failures
        return {"code": "document_unreadable", "error": str(exc)}
