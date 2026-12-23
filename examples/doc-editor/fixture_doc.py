"""Build the owned DOCX shared by the tool regression and worker cases."""
from __future__ import annotations

from pathlib import Path

SOURCE = "review.docx"
BEFORE = "附录 A"
AFTER = "附录 B"


def write_document(path: Path) -> None:
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    doc = Document()
    doc.add_heading("验收记录", level=1)
    target = doc.add_paragraph("本轮结论请核对 ")
    target.add_run("附录").italic = True
    target.add_run(" A").font.size = Pt(12)
    target.add_run("，详见")
    link = OxmlElement("w:hyperlink")
    relationship = target.part.relate_to(
        "https://example.invalid/reference", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    link.set(qn("r:id"), relationship)
    run = OxmlElement("w:r")
    copy = OxmlElement("w:t")
    copy.text = "参考条目"
    run.append(copy)
    link.append(run)
    target._p.append(link)
    doc.add_paragraph("历史版本继续引用附录 A。")
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).paragraphs[0].add_run("归档标签 附录 A").bold = True
    doc.save(path)
