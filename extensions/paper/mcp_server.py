"""Paper research MCP: local document search, text extraction, DOCX edits."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import zipfile
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

EXTENSIONS_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EXTENSIONS_ROOT), str(EXTENSIONS_ROOT.parent)]

from _common import ok, serve  # noqa: E402

from extensions.paper.docx_edit import WORD, replace_docx_text  # noqa: E402
from forchat.policy import Policy  # noqa: E402
from forchat.workspace_scan import iter_files  # noqa: E402

TEXT_EXT = {".md", ".txt", ".markdown", ".rst", ".csv", ".tex", ".json"}
DOC_EXT = TEXT_EXT | {".docx", ".pdf"}
DOCX_NAMESPACES = (WORD, "{http://purl.oclc.org/ooxml/wordprocessingml/main}")
DOCX_TEXT = {namespace + "t" for namespace in DOCX_NAMESPACES}
DOCX_SEPARATORS = {namespace + tag for namespace in DOCX_NAMESPACES for tag in ("p", "tab", "br", "cr")}

TOOLS = [
    {
        "name": "search_documents",
        "_meta": {"forchat/workspacePaths": {"root": "."}},
        "description": "在目录内按关键词搜索 Markdown/TXT/DOCX/PDF，返回命中片段。",
        "inputSchema": {"type": "object", "properties": {
            "root": {"type": "string", "description": "搜索根目录，默认当前目录"},
            "query": {"type": "string"},
            "extensions": {"type": "string", "description": "逗号分隔，默认 .md,.txt,.docx,.pdf"},
            "max_results": {"type": "integer", "default": 20},
        }, "required": ["query"]},
    },
    {
        "name": "read_document",
        "_meta": {"forchat/workspacePaths": {"path": None}},
        "description": "读取 Markdown/TXT/DOCX/PDF 文本，返回路径、字符数、内容。",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string"},
            "max_chars": {"type": "integer", "default": 50000},
        }, "required": ["path"]},
    },
    {
        "name": "document_outline",
        "_meta": {"forchat/workspacePaths": {"path": None}},
        "description": "提取 Markdown 标题，或 DOCX 的正文段落索引、正文和文件 sha256。",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string"},
        }, "required": ["path"]},
    },
    {
        "name": "replace_docx_text",
        "_meta": {"forchat/workspacePaths": {"path": None}},
        "description": "在 DOCX 中精确改字，保留行内结构。局部编辑带大纲返回的 paragraph_index 和 expected_sha256。重复匹配默认拒绝。命中才备份写入，返回实际路径与替换次数。",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string"},
            "old": {"type": "string"},
            "new": {"type": "string"},
            "paragraph_index": {"type": "integer", "minimum": 0, "description": "大纲中正文段落的 index"},
            "expected_sha256": {"type": "string", "description": "大纲返回的文件版本"},
            "replace_all": {"type": "boolean", "default": False,
                            "description": "明确要求时修改范围内的所有精确匹配"},
        }, "required": ["path", "old", "new"]},
    },
]


def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as bundle:
        names = [name for name in bundle.namelist() if name.startswith("word/") and name.endswith(".xml")]
        if "word/document.xml" not in names:
            raise ValueError("document body unavailable")
        chunks: list[str] = []
        for name in names:
            root = ElementTree.fromstring(bundle.read(name))
            chunks.append(" ")
            for node in root.iter():
                if node.tag in DOCX_TEXT and node.text:
                    chunks.append(node.text)
                elif node.tag in DOCX_SEPARATORS:
                    chunks.append(" ")
    return " ".join("".join(chunks).split())


def _text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in TEXT_EXT:
        return path.read_text(encoding="utf-8", errors="replace")
    if suffix == ".docx":
        return _docx_text(path)
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader  # type: ignore
        except ImportError as exc:
            raise ValueError("PDF reader unavailable") from exc
        try:
            text = "\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
        except Exception as exc:  # third-party parser errors are document failures
            raise ValueError("PDF text extraction failed") from exc
        if not text.strip():
            raise ValueError("text extraction unavailable")
        return text
    raise ValueError("unsupported document type")


def _document_error(path: Path, error: Exception) -> dict:
    return {"path": str(path), "code": "document_unreadable", "error": str(error)}


def _extraction(path: Path) -> tuple[str, dict | None]:
    try:
        return _text(path), None
    except (OSError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
        return "", _document_error(path, exc)


def search_documents(args: dict) -> str:
    root = Path(str(args.get("root") or ".")).expanduser().resolve()
    query = str(args.get("query") or "").strip()
    if not query:
        return json.dumps({"error": "query is required"}, ensure_ascii=False)
    if not root.is_dir():
        return json.dumps({"error": "search root not found", "root": str(root)}, ensure_ascii=False)
    raw_ext = str(args.get("extensions") or ".md,.txt,.docx,.pdf")
    suffixes = {item.strip().lower() if item.strip().startswith(".") else "." + item.strip().lower()
                for item in raw_ext.split(",") if item.strip()}
    suffixes &= DOC_EXT
    limit = max(1, min(100, int(args.get("max_results") or 20)))
    hits: list[dict] = []
    unreadable: list[dict] = []
    unreadable_count = 0
    policy = Policy(root)
    for path in sorted(iter_files(root, max_bytes=None)):
        if len(hits) >= limit:
            break
        if path.suffix.lower() not in suffixes or policy.check("read", json.dumps({"path": str(path)})):
            continue
        text, error = _extraction(path)
        if error is not None:
            unreadable_count += 1
            if len(unreadable) < limit:
                unreadable.append(error)
            continue
        position = text.casefold().find(query.casefold())
        if position < 0:
            continue
        start = max(0, position - 120)
        hits.append({
            "path": str(path),
            "snippet": text[start: position + len(query) + 220].replace("\n", " "),
        })
    return json.dumps({"root": str(root), "query": query, "count": len(hits), "hits": hits,
                       "unreadable": unreadable, "unreadable_count": unreadable_count,
                       "limit_reached": len(hits) >= limit},
                      ensure_ascii=False, indent=2)


def read_document(args: dict) -> str:
    path = Path(str(args.get("path") or "")).expanduser().resolve()
    if not path.is_file():
        return json.dumps({"error": "document not found", "path": str(path)}, ensure_ascii=False)
    text, error = _extraction(path)
    if error is not None:
        return json.dumps(error, ensure_ascii=False)
    limit = max(1000, min(200000, int(args.get("max_chars") or 50000)))
    return json.dumps({"path": str(path), "chars": len(text), "truncated": len(text) > limit,
                       "text": text[:limit]}, ensure_ascii=False)


def document_outline(args: dict) -> str:
    path = Path(str(args.get("path") or "")).expanduser().resolve()
    if not path.is_file():
        return json.dumps({"error": "document not found"}, ensure_ascii=False)
    if path.suffix.lower() == ".docx":
        try:
            from docx import Document  # type: ignore
        except ImportError:
            return json.dumps({"error": "python-docx not installed; read_document works for plain text extraction"},
                              ensure_ascii=False)
        try:
            source = path.read_bytes()
            doc = Document(BytesIO(source))
            rows = [{"index": i, "style": p.style.name, "text": p.text}
                    for i, p in enumerate(doc.paragraphs) if p.text.strip()]
        except Exception as exc:  # third-party parser errors are document failures
            return json.dumps(_document_error(path, exc), ensure_ascii=False)
        return json.dumps({"path": str(path), "sha256": hashlib.sha256(source).hexdigest(),
                           "paragraphs": rows[:300]}, ensure_ascii=False, indent=2)
    text, error = _extraction(path)
    if error is not None:
        return json.dumps(error, ensure_ascii=False)
    headings = [line for line in text.splitlines() if re.match(r"^\s{0,3}#{1,6}\s+", line)]
    return json.dumps({"path": str(path), "headings": headings[:200]}, ensure_ascii=False, indent=2)


def handle(name: str, args: dict) -> dict:
    if name == "search_documents":
        return ok(search_documents(args))
    if name == "read_document":
        return ok(read_document(args))
    if name == "document_outline":
        return ok(document_outline(args))
    if name == "replace_docx_text":
        return ok(replace_docx_text(args))
    return ok(f"unknown tool: {name}", True)


if __name__ == "__main__":
    raise SystemExit(serve("paper-tools", "0.1.0", TOOLS, handle))
