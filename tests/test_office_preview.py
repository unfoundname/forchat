"""Read-only Office previews preserve structure and bound untrusted input."""

import io
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from PIL import Image

from forchat.office_preview import OfficePreviewError, office_preview


def _archive(parts: dict[str, str | bytes]) -> bytes:
    stream = io.BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as output:
        for name, content in parts.items():
            output.writestr(name, content)
    return stream.getvalue()


def test_word_headings_runs_tables_and_embedded_image_are_ordered():
    png = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(png, "PNG")
    content = _archive({
        "word/document.xml": """
            <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                        xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
                        xmlns:a="drawing" xmlns:wp="properties"><w:body>
            <w:p><w:pPr><w:pStyle w:val="Heading2"/><w:jc w:val="center"/></w:pPr>
              <w:r><w:rPr><w:b/></w:rPr><w:t>结论</w:t></w:r>
              <w:hyperlink r:id="r2"><w:r><w:t>详情</w:t></w:r></w:hyperlink></w:p>
            <w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/><w:vMerge w:val="restart"/></w:tcPr>
              <w:p><w:r><w:t>工件</w:t></w:r></w:p></w:tc></w:tr>
              <w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/><w:vMerge/></w:tcPr><w:p/></w:tc></w:tr>
            </w:tbl>
            <w:p><w:r><w:drawing><wp:docPr descr="封面"/>
              <a:blip r:embed="r1"/></w:drawing></w:r></w:p>
            <w:p><w:r><w:drawing><a:blip r:embed="r2"/></w:drawing></w:r></w:p>
            </w:body></w:document>
            """,
        "word/_rels/document.xml.rels": """
            <Relationships><Relationship Id="r1" Target="media/image.png"/>
            <Relationship Id="r2" TargetMode="External" Target="https://example.invalid"/>
            </Relationships>
            """,
        "word/media/image.png": png.getvalue(),
    })
    model = office_preview("报告.DOCX", content)
    assert model["kind"] == "docx"
    assert model["truncated"] is False
    heading, table, graphic, external = model["blocks"]
    assert heading == {"type": "heading", "level": 2, "align": "center",
                       "runs": [{"text": "结论", "bold": True}, {"text": "详情"}]}
    assert table["rows"][0]["cells"][0] == {
        "rowSpan": 2, "colSpan": 2, "blocks": [{"type": "paragraph", "runs": [{"text": "工件"}]}],
    }
    assert table["rows"][1]["cells"] == []
    assert graphic["runs"][0]["image"]["src"].startswith("data:image/png;base64,")
    assert graphic["runs"][0]["image"]["alt"] == "封面"
    assert external["runs"] == []


def _workbook(first_sheet: str, second_sheet: str = "<worksheet><sheetData/></worksheet>") -> bytes:
    return _archive({
        "xl/workbook.xml": """
            <workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
            <sheets><sheet name="费用汇总" r:id="r1"/><sheet name="明细" r:id="r2"/></sheets>
            </workbook>
            """,
        "xl/_rels/workbook.xml.rels": """
            <Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/>
            <Relationship Id="r2" Target="/xl/worksheets/sheet2.xml"/></Relationships>
            """,
        "xl/sharedStrings.xml": "<sst><si><r><t>预览</t></r><r><t>正常</t></r></si></sst>",
        "xl/styles.xml": '<styleSheet><cellXfs><xf numFmtId="14"/><xf numFmtId="10"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": first_sheet,
        "xl/worksheets/sheet2.xml": second_sheet,
    })


def test_excel_sheet_values_are_typed_and_formulas_use_only_cached_values():
    model = office_preview("费用.xlsx", _workbook("""
        <worksheet><sheetData>
        <row r="2"><c r="A2" t="s"><v>0</v></c><c r="C2" t="b"><v>1</v></c>
          <c r="D2" s="0"><v>60</v></c><c r="E2" s="1"><v>0.125</v></c>
          <c r="F2"><f>SUM(A1:A2)</f><v>12</v></c><c r="G2"><f>1+1</f></c></row>
        <row r="4"><c r="A4" t="inlineStr"><is><t>合并标题</t></is></c></row>
        </sheetData><mergeCells><mergeCell ref="A4:C5"/></mergeCells></worksheet>
        """))
    assert model["kind"] == "xlsx"
    assert model["truncated"] is False
    summary, detail = model["sheets"]
    assert (summary["name"], summary["rowCount"], summary["columnCount"]) == ("费用汇总", 5, 7)
    assert detail["name"] == "明细" and detail["rows"] == []
    assert summary["rows"][0] == {"index": 2, "cells": [
        {"column": 1, "type": "text", "value": "预览正常"},
        {"column": 3, "type": "boolean", "value": True, "display": "TRUE"},
        {"column": 4, "type": "date", "value": "1900-02-29"},
        {"column": 5, "type": "number", "value": 0.125, "display": "12.50%"},
        {"column": 6, "type": "number", "value": 12, "formula": "=SUM(A1:A2)"},
        {"column": 7, "type": "blank", "value": None, "formula": "=1+1", "display": "=1+1"},
    ]}
    assert summary["merges"] == [{"startRow": 4, "startColumn": 1, "endRow": 5, "endColumn": 3}]


def test_excel_limits_clip_the_reported_region():
    model = office_preview("wide.xlsx", _workbook("""
        <worksheet><sheetData>
        <row r="250"><c r="A250"><v>1</v></c><c r="XFD250"><v>2</v></c></row>
        <row r="1000000"><c r="A1000000"><v>3</v></c></row>
        </sheetData><mergeCells><mergeCell ref="AX249:XFD1000000"/></mergeCells></worksheet>
        """))
    sheet = model["sheets"][0]
    assert model["truncated"] is True and sheet["truncated"] is True
    assert sheet["rowCount"] == 250 and sheet["columnCount"] == 64
    assert sheet["rows"] == [{"index": 250, "cells": [{"column": 1, "type": "number", "value": 1}]}]
    assert sheet["merges"][0]["endRow"] == 250 and sheet["merges"][0]["endColumn"] == 64


def test_corrupt_and_legacy_files_fail_with_the_same_public_exception():
    with pytest.raises(OfficePreviewError):
        office_preview("legacy.doc", b"")
    with pytest.raises(OfficePreviewError):
        office_preview("corrupt.docx", b"bad input")


def test_office_preview_rejects_dtd_and_oversized_archive_parts():
    doc = '<!DOCTYPE document [<!ENTITY secret "external">]><document><body>&secret;</body></document>'
    with pytest.raises(OfficePreviewError, match="XML"):
        office_preview("untrusted.docx", _archive({"word/document.xml": doc.encode("utf-16")}))
    with pytest.raises(OfficePreviewError, match="上限"):
        office_preview("too-large.docx", _archive({"word/document.xml": b"x" * (8 * 1024 * 1024 + 1)}))
