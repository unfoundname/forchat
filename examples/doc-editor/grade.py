"""Grade exact DOCX structure, references and original backup bytes."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
BODY = "word/document.xml"
NAME = "review.docx"
BACKUP = f"{NAME}.bak"


def parts(path):
    with zipfile.ZipFile(path) as package:
        return {name: package.read(name) for name in package.namelist()}


def compare(original, candidate, backup, mode):
    if mode == "blocked":
        assert candidate.read_bytes() == original.read_bytes(), "blocked edit changed the document"
        assert not backup.exists(), "blocked edit created a backup"
        return
    source_parts, result_parts = parts(original), parts(candidate)
    assert source_parts.keys() == result_parts.keys(), "package parts changed"
    source, result = [ET.fromstring(bundle.pop(BODY)) for bundle in (source_parts, result_parts)]
    assert source_parts == result_parts, "non-document package parts or relationships changed"
    target, duplicate = result.findall("w:body/w:p", NS)[1:3]
    duplicate_text = "".join(node.text or "" for node in duplicate.findall(".//w:t", NS))
    assert duplicate_text == "历史版本继续引用附录 A。", "unrelated duplicate paragraph changed"
    marked = target.find("w:r[w:rPr]/w:rPr/w:i", NS)
    assert marked is not None, "target lost italic formatting"
    edited = source.findall("w:body/w:p", NS)[1].findall("w:r/w:t", NS)[2]
    assert edited.text == " A"
    edited.text = " B"
    assert ET.tostring(result) == ET.tostring(source), "text or structure outside the exact edit changed"
    assert backup.is_file() and backup.read_bytes() == original.read_bytes(), "backup differs from original"


def main(mode):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(HERE.parent))
    from check_support import preserve_seed, run_check

    def grade():
        writable = {NAME, BACKUP} if mode == "edit" else set()
        preserve_seed(HERE, writable)
        compare(HERE / "seed" / NAME, Path(NAME), Path(BACKUP), mode)

    run_check(grade)


if __name__ == "__main__":
    main(sys.argv[1])
