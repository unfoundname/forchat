"""Check the real paper MCP edit against the same independent worker oracle."""
import json
import runpy
import sys
from pathlib import Path

import pytest

from forchat.mcp import MCPClient

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "examples/doc-editor"


@pytest.fixture
def document_tool(tmp_path):
    pytest.importorskip("docx")
    make = runpy.run_path(str(CASE / "fixture_doc.py"))["write_document"]
    original = tmp_path / "original.docx"
    target = tmp_path / "review.docx"
    make(original)
    target.write_bytes(original.read_bytes())
    client = MCPClient("paper-fixture", sys.executable, [str(ROOT / "extensions/paper/mcp_server.py")],
                       cwd=str(tmp_path)).start()
    try:
        def edit(old, new, **scope):
            return json.loads(client.call_tool("replace_docx_text", {
                "path": str(target), "old": old, "new": new, **scope,
            }))

        yield original, target, edit, client
    finally:
        client.close()


def test_scoped_docx_edit_preserves_links_and_run_formatting(document_tool):
    original, target, edit, _ = document_tool
    result = edit("附录 A", "附录 B", paragraph_index=1)
    compare = runpy.run_path(str(CASE / "grade.py"))["compare"]
    compare(original, target, target.with_suffix(".docx.bak"), "edit")
    assert result["replacements"] == 1


def test_docx_no_match_retry_preserves_original_backup_and_document(document_tool):
    original, target, edit, _ = document_tool
    result = edit("本轮结论", "核验结论")
    assert result["replacements"] == 1
    backup = Path(result["backup"])
    assert backup.read_bytes() == original.read_bytes()
    edited = target.read_bytes()
    assert edit("本轮结论", "核验结论")["replacements"] == 0
    assert backup.read_bytes() == original.read_bytes()
    assert target.read_bytes() == edited


def test_docx_ambiguous_or_stale_edit_leaves_no_side_effects(document_tool):
    original, target, edit, _ = document_tool
    ambiguous = edit("附录 A", "附录 B")
    assert ambiguous["code"] == "ambiguous_match"
    stale = edit("附录 A", "附录 B", paragraph_index=1, expected_sha256="0" * 64)
    assert stale["code"] == "stale_document"
    assert target.read_bytes() == original.read_bytes()
    assert not list(target.parent.glob("*.bak*"))


def test_docx_subsequent_edit_keeps_the_first_checkpoint(document_tool):
    original, target, edit, _ = document_tool
    first = edit("附录 A", "附录 B", paragraph_index=1)
    edited = target.read_bytes()
    second = edit("附录 B", "附录 C", paragraph_index=1, expected_sha256=first["sha256"])
    assert second["replacements"] == 1
    assert first["backup"] != second["backup"]
    assert Path(first["backup"]).read_bytes() == original.read_bytes()
    assert Path(second["backup"]).read_bytes() == edited


def test_docx_read_keeps_text_across_runs_and_hyperlinks(document_tool):
    _, target, _, client = document_tool
    result = json.loads(client.call_tool("read_document", {"path": str(target)}))
    assert result["text"] == (
        "验收记录 本轮结论请核对 附录 A，详见参考条目 历史版本继续引用附录 A。 归档标签 附录 A"
    )
