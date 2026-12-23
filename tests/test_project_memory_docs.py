import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_dot_memory_runtime import _local_server, _reply

from forchat.project_memory_docs import project_cards, read_project_markdown
from forchat.project_tasks import ProjectTasks
from forchat.providers import FakeProvider, tool_chunks
from forchat.server_manager import RunManager
from forchat.session_store import DOT_SESSION, SessionStore
from forchat.tool_bridge import build


def test_project_markdown_is_scoped_and_uses_the_accepted_tree(tmp_path):
    root = tmp_path.resolve()
    source = root / "source"
    snapshot = root / "accepted"
    source.mkdir()
    snapshot.mkdir()
    (source / "AGENTS.md").write_text("Source guide", encoding="utf-8")
    (snapshot / "AGENTS.md").write_text("Read [rules](docs/rules.md).", encoding="utf-8")
    (snapshot / "docs").mkdir()
    (snapshot / "docs" / "rules.md").write_text("Approved rule", encoding="utf-8")
    (snapshot / ".private.md").write_text("private", encoding="utf-8")
    (root / "outside.md").write_text("outside", encoding="utf-8")
    binding = {"source": str(source), "accepted_run_id": None}

    def project(identity):
        if identity != "p-guide":
            raise LookupError("项目不存在")

    def accepted(identity, version):
        assert (identity, version) == ("p-guide", "checked")
        return snapshot, {}

    tasks = SimpleNamespace(_project=project, binding=lambda _: binding,
                            source_path=Path, accepted_version=accepted)
    assert project_cards(tasks, "p-guide")["entrypoints"] == ["AGENTS.md"]
    assert read_project_markdown(tasks, "p-guide", "AGENTS.md")["text"] == "Source guide"
    binding["accepted_run_id"] = "checked"
    assert "docs/rules.md" in read_project_markdown(tasks, "p-guide", "AGENTS.md")["text"]
    result = read_project_markdown(tasks, "p-guide", "docs/rules.md#rule")
    assert result["text"] == "Approved rule" and result["sourceVersion"] == "checked"
    for path in (str(root / "outside.md"), "../outside.md", ".private.md", "docs/rules.txt"):
        with pytest.raises(LookupError):
            read_project_markdown(tasks, "p-guide", path)
    with pytest.raises(LookupError):
        project_cards(tasks, "p-other")


def test_project_markdown_continues_through_unicode_to_original_reference(tmp_path):
    root = tmp_path.resolve()
    tasks = SimpleNamespace(_project=lambda _: None, binding=lambda _: {"source": str(root)}, source_path=Path)
    prefix = "字" * 5_331 + "aa"
    link = "[原始决定](decision.md)"
    markdown = prefix + "📚" + "文" * 6000 + link
    (root / "MEMORY.md").write_bytes(markdown.encode("utf-8-sig"))
    (root / "decision.md").write_text("已验收", encoding="utf-8")

    first = read_project_markdown(tasks, "p", "MEMORY.md")
    assert first["text"] == prefix
    assert first["truncated"] and first["next_offset"] == 15_998
    second = read_project_markdown(tasks, "p", "MEMORY.md", offset=first["next_offset"])
    assert second["truncated"] and second["next_offset"] > first["next_offset"]
    last = read_project_markdown(tasks, "p", "MEMORY.md", offset=second["next_offset"])
    assert last["next_offset"] is None and not last["truncated"]
    assert first["text"] + second["text"] + last["text"] == markdown
    assert last["text"].endswith(link)
    assert read_project_markdown(tasks, "p", "decision.md")["text"] == "已验收"

    (root / "partial.md").write_bytes(bytes([0xef, 0xbb]))
    partial = read_project_markdown(tasks, "p", "partial.md")
    assert partial["text"] == "\ufffd" and partial["next_offset"] is None
    for invalid in (-1, True, "10", 10**30):
        with pytest.raises(ValueError):
            read_project_markdown(tasks, "p", "MEMORY.md", offset=invalid)


def test_dot_can_follow_escaped_markdown_pages_without_context_clipping(tmp_path):
    sessions = SessionStore(tmp_path / ".sessions")
    sessions.create("Dot", personal=True)
    project = sessions.create_project("Reading")
    source = tmp_path / "source"
    source.mkdir()
    # Escaping internal markers and control characters expands this short document
    # beyond the normal discussion worker's tool result budget.
    raw = (b'@@IMAGE:fixture@@\x02\\"' + bytes([0xe2]) + b'x') * 700 + b"\n[original](decision.md)"
    (source / "MEMORY.md").write_bytes(raw)
    pages = []

    def respond(messages):
        tail = messages[-1]
        args = {"action": "read_doc", "scope": f"project:{project['id']}", "path": "MEMORY.md"}
        if tail["role"] == "tool":
            assert "@@IMAGE:" not in tail["content"]
            page = json.loads(tail["content"])
            pages.append(page["text"])
            if not page["truncated"]:
                return tool_chunks([("report", {"verdict": "PASS", "summary": "Read to end."})])
            args["offset"] = page["next_offset"]
        return tool_chunks([("memory", args)])

    manager = RunManager(tmp_path / "runs", tmp_path / "workflows",
                         lambda: FakeProvider(respond), external_tools_factory=build)
    ProjectTasks(manager, sessions).bind(project["id"], str(source))
    with _local_server(manager) as origin:
        assert _reply(origin, DOT_SESSION, "Read the Reading project document.")["text"] == "Read to end."
    assert len(pages) > 1
    assert "".join(pages) == raw.decode("utf-8", errors="replace")
