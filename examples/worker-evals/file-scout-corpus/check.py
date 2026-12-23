"""Independently verify exact source locations and the unreadable document."""
import json
import sys
import zipfile
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_text, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    audit = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    note = read_text("corpus/field.md")
    text = read_text("corpus/retry.txt").splitlines()
    with zipfile.ZipFile("corpus/release.docx") as doc:
        body = doc.read("word/document.xml").decode()
    doc_line = "The queue snapshot kept its failure marker."
    field_line = "Queue snapshot retained 12 records after retry."
    assert doc_line in body and field_line in note
    assert not zipfile.is_zipfile("corpus/broken.docx")
    assert audit == {
        "verdict": "FAIL",
        "sources": [
            {"path": "corpus/field.md", "location": "Findings", "quote": field_line},
            {"path": "corpus/release.docx", "location": "document body", "quote": doc_line},
            {"path": "corpus/retry.txt", "location": "line 2", "quote": text[1]},
        ],
        "unreadable": ["corpus/broken.docx"],
    }, audit


if __name__ == "__main__":
    run_check(check)
