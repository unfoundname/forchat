"""MCP extensions and their heavyweight workers."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support import git, run

from forchat import registry
from forchat.isolation import workspace_scope
from forchat.mcp import MCPClient
from forchat.mcp_bridge import close_all, connect_from_config, register_server_tool
from forchat.policy import Policy
from forchat.primitives import WorkflowDef
from forchat.primitives.worker_catalog import load_worker_catalog
from forchat.tool_bridge import known_names
from forchat.worktree import initialize_snapshot_repository

ROOT = Path(__file__).resolve().parents[1]


def _client(name: str) -> MCPClient:
    return MCPClient(name, sys.executable, [str(ROOT / "extensions" / name / "mcp_server.py")],
                     cwd=str(ROOT)).start()


def test_frontend_design_extension() -> None:
    client = _client("frontend_design")
    try:
        assert client.call_tool("design_tokens", {"tone": "dark-tech"}).find("colors") >= 0
        assert client.call_tool("layout_plan", {"page": "detail"}).find("sections") >= 0
    finally:
        client.close()


def test_code_review_extension() -> None:
    client = _client("code_review")
    try:
        result = client.call_tool("review_file", {"path": str(ROOT / "forchat" / "isolation.py")})
        assert result.startswith(("PASS", "REVIEW")), result[:100]
    finally:
        client.close()


def test_code_review_diff_checks_added_lines_in_worker_checkout(tmp_path, monkeypatch):
    project = tmp_path / "candidate"
    project.mkdir()

    source = project / "验证 笔记.txt"
    nested = project / "module"
    nested.mkdir()
    clean = nested / "clean.txt"
    contents = ["start", "# TODO remove", 'print("existing")', *[str(i) for i in range(20)], "end"]
    source.write_text("\n".join(contents) + "\n", encoding="utf-8")
    clean.write_text("initial\n", encoding="utf-8")
    initialize_snapshot_repository(project)
    monkeypatch.setattr(registry, "REGISTRY", registry.REGISTRY.copy())
    client = _client("code_review")
    try:
        spec = next(item for item in client.list_tools() if item["name"] == "review_diff")
        tool = register_server_tool("review_fixture", client, spec)
        with workspace_scope(project):
            def review():
                return registry.execute(tool, "{}")

            assert review().startswith("NO_CHANGES\n")
            contents[1] = "finished"
            source.write_text("\n".join(contents) + "\n", encoding="utf-8")
            assert review().startswith("PASS\n")  # Removed TODO and adjacent existing print.
            contents[1] = "++ TODO candidate"
            contents[-1] = 'print("new")'
            source.write_text("\n".join(contents) + "\n", encoding="utf-8")
            clean.write_text("initial\n# FIXME candidate\n", encoding="utf-8")
            report = review().splitlines()
            assert report[0] == "REVIEW"
            assert set(report[2:]) == {
                f"- {source.name}:2: TODO/FIXME", f"- {source.name}:{len(contents)}: debug statement",
                "- module/clean.txt:2: TODO/FIXME",
            }
            full_patch = registry.execute(tool, '{"include_diff":true}')
            assert '+print("new")' in full_patch and "+# FIXME candidate" in full_patch
            scoped = registry.execute(tool, '{"cwd":"module"}').splitlines()
            assert scoped[2:] == ["- clean.txt:2: TODO/FIXME"]
            patch = registry.execute(tool, '{"cwd":"module","include_diff":true}')
            assert "diff --git a/clean.txt b/clean.txt" in patch
            assert "+# FIXME candidate" in patch and source.name not in patch and 'print("new")' not in patch
            refused = registry.execute(tool, '{"cwd":"..","include_diff":true}')
            assert refused.startswith("错误") and "工作区" in refused and "diff --git" not in refused
            git(project, "restore", "--", source.name)
            clean.unlink()
            assert review().startswith("NO_ADDED_LINES\n")
    finally:
        client.close()


def test_code_review_diff_frozen_candidate_survives_uncommitted_repair(tmp_path):
    source = tmp_path / "example.txt"
    source.write_text("initial\n", encoding="utf-8")
    initialize_snapshot_repository(tmp_path)
    base = git(tmp_path, "rev-parse", "HEAD")
    source.write_text("# TODO pending\nfrozen source marker\n", encoding="utf-8")
    git(tmp_path, "commit", "-qam", "candidate")
    candidate = git(tmp_path, "rev-parse", "HEAD")
    source.write_text("dirty worktree marker\n", encoding="utf-8")
    client = _client("code_review")
    try:
        args = {"cwd": str(tmp_path), "base": base}
        assert client.call_tool("review_diff", args).startswith("PASS\n")
        reviewed = client.call_tool("review_diff", {**args, "candidate": candidate})
        assert reviewed.startswith("REVIEW\n") and "- example.txt:1: TODO/FIXME" in reviewed
        assert f"base={base} candidate={candidate}" in reviewed
        assert "diff --git" not in reviewed and "frozen source marker" not in reviewed
        combined = client.call_tool("review_diff", {**args, "candidate": candidate, "include_diff": True})
        assert combined.startswith(reviewed + "\n")
        assert "DIFF complete=true truncated=false omitted_sections=0 redacted_lines=0" in combined
        assert "+frozen source marker" in combined and "dirty worktree marker" not in combined
        wrong_type = client.call_tool("review_diff", {**args, "candidate": candidate, "include_diff": "true"})
        assert wrong_type == "git diff failed: include_diff must be a boolean"
        for invalid in ("", "--cached", "missing", "HEAD^{tree}"):
            error = client.call_tool("review_diff", {**args, "candidate": invalid})
            assert error.startswith("git diff failed:") and "candidate" in error
        error = client.call_tool("review_diff", {**args, "base": "missing", "candidate": candidate})
        assert error.startswith("git diff failed:") and "base" in error
    finally:
        client.close()


def test_code_review_diff_limits_patch_and_keeps_protected_content_out(tmp_path):
    context = 'api_key = "context-fixture-literal"\n'
    files = {".env": "APP_MESSAGE=baseline\n", "config.py": 'password = "deleted-fixture-literal"\n' + context,
             "large.txt": "baseline\n"}
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    binary = tmp_path / "record.bin"
    binary.write_bytes(b"\x00baseline\x00")
    initialize_snapshot_repository(tmp_path)
    (tmp_path / ".env").write_text("APP_MESSAGE=protected fixture marker\n", encoding="utf-8")
    (tmp_path / "config.py").write_text('token = "redact-this-fixture-literal"\n' + context, encoding="utf-8")
    binary.write_bytes(b"\x00bounded binary fixture marker\x00")
    (tmp_path / "large.txt").write_text(
        "".join(f"visible patch row {index:03} " + "x" * 90 + "\n" for index in range(250)), encoding="utf-8",
    )

    client = _client("code_review")
    try:
        args = {"cwd": str(tmp_path)}
        spec = next(item for item in client.list_tools() if item["name"] == "review_diff")
        field = spec["inputSchema"]["properties"]["include_diff"]
        assert field["type"] == "boolean" and field.get("default", False) is False
        summary = client.call_tool("review_diff", args)
        assert "diff --git" not in summary and "visible patch row" not in summary
        report = client.call_tool("review_diff", {**args, "include_diff": True})
        assert report.startswith(summary + "\n")
        assert "DIFF complete=false truncated=true omitted_sections=2 redacted_lines=3" in report
        assert len(report) <= 12000 and "+visible patch row 000" in report
        assert not any(value in report for value in ("protected fixture marker", "redact-this-fixture-literal",
                                                     "deleted-fixture-literal", "context-fixture-literal",
                                                     "bounded binary fixture marker"))
    finally:
        client.close()


def test_code_graph_extension() -> None:
    client = _client("code_graph")
    try:
        result = client.call_tool("find_symbol", {"name": "IsolationPolicy", "path": str(ROOT / "forchat")})
        assert "IsolationPolicy" in result
    finally:
        client.close()


def test_code_graph_reads_a_run_workspace_and_keeps_relative_edges(tmp_path, monkeypatch):
    workspace = tmp_path / ".runs" / "workspace"
    seed = ROOT / "examples/worker-evals/code-grapher-package/seed"
    shutil.copytree(seed, workspace)
    monkeypatch.setattr(registry, "REGISTRY", registry.REGISTRY.copy())
    client = _client("code_graph")
    try:
        tools = {item["name"]: register_server_tool("graph_fixture", client, item) for item in client.list_tools()}
        with workspace_scope(workspace):
            imports = json.loads(registry.execute(tools["imports"], '{"path":"graphpkg"}'))
            symbols = json.loads(registry.execute(tools["find_symbol"], '{"path":"graphpkg","name":"snapshot"}'))
        service = str(workspace / "graphpkg/service.py")
        assert imports[service] == [".core", ".missing"]
        assert imports[str(workspace / "graphpkg/dashboard.py")] == [".service", "json"]
        assert [(hit["name"], Path(hit["path"]).name, hit["line"]) for hit in symbols["hits"]] == [
            ("snapshot", "core.py", 1), ("checked_snapshot", "service.py", 5),
        ]
    finally:
        client.close()


def test_graph_cli_keeps_missing_local_modules_out_of_external_imports():
    fixture = ROOT / "examples/worker-evals/code-grapher-package/seed"
    script = ROOT / "skills/code-graph/scripts/graph.py"
    result = subprocess.run([sys.executable, "-X", "utf8", str(script), str(fixture)],
                            text=True, encoding="utf-8", errors="replace",
                            capture_output=True, timeout=10, check=True)
    assert "外部依赖: json\n" in result.stdout
    assert "graphpkg.service -> .missing   (line 2)" in result.stdout
    assert "graphpkg.service -> graphpkg.core   (line 1)" in result.stdout


def test_document_tools_bind_relative_paths_to_worker_workspace(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    (workspace / "corpus").mkdir(parents=True)
    (workspace / "corpus/evidence.md").write_text("Queue snapshot marker.", encoding="utf-8")
    inherited_cwd = tmp_path / "server-home"
    inherited_cwd.mkdir()
    monkeypatch.setattr(registry, "REGISTRY", registry.REGISTRY.copy())
    client = MCPClient("paper-fixture", sys.executable, [str(ROOT / "extensions/paper/mcp_server.py")],
                       cwd=str(inherited_cwd)).start()
    try:
        tools = {spec["name"]: register_server_tool("paper_fixture", client, spec) for spec in client.list_tools()}
        search, read = tools["search_documents"], tools["read_document"]
        policy = Policy(workspace)
        assert policy.check(search, json.dumps({"root": "outside-corpus"}), ["corpus"])
        assert policy.check(search, json.dumps({"query": "queue"}), ["corpus"])
        query = json.dumps({"root": "corpus", "query": "queue snapshot"})
        assert policy.check(search, query, ["corpus"]) is None
        read_args = json.dumps({"path": "corpus/evidence.md", "cwd": "corpus"})
        assert policy.check(read, read_args, ["corpus/evidence.md"]) is None
        with workspace_scope(workspace):
            result = json.loads(registry.execute(search, query))
            assert result["count"] == 1
            assert Path(result["hits"][0]["path"]) == workspace / "corpus/evidence.md"
            text = json.loads(registry.execute(read, json.dumps({"path": "corpus/evidence.md"})))
            assert text["text"] == "Queue snapshot marker."
    finally:
        client.close()


def test_paper_search_keeps_hits_and_reports_a_broken_document(tmp_path):
    (tmp_path / "broken.docx").write_text("invalid DOCX", encoding="utf-8")
    (tmp_path / "evidence.md").write_text("Queue snapshot marker.", encoding="utf-8")
    cache = tmp_path / "node_modules"
    cache.mkdir()
    (cache / "generated.md").write_text("Queue snapshot cache copy.", encoding="utf-8")
    client = _client("paper")
    try:
        result = json.loads(client.call_tool("search_documents", {"root": str(tmp_path), "query": "queue snapshot"}))
        assert [Path(item["path"]).name for item in result["hits"]] == ["evidence.md"]
        assert [(Path(item["path"]).name, item["code"]) for item in result["unreadable"]] == [
            ("broken.docx", "document_unreadable"),
        ]
        failed = json.loads(client.call_tool("read_document", {"path": str(tmp_path / "broken.docx")}))
        assert failed["code"] == "document_unreadable"
        readable = json.loads(client.call_tool("read_document", {"path": str(tmp_path / "evidence.md")}))
        assert readable["text"] == "Queue snapshot marker."
    finally:
        client.close()


def test_ui_acceptance_reads_its_frozen_manifest(tmp_path):
    from forchat.primitives import Runtime, RunWorkspace
    from forchat.providers import FakeProvider, tool_chunks
    from forchat.tool_bridge import build

    workspace = RunWorkspace.at(tmp_path / "workspace")
    (workspace.root / "review-package.json").write_text('{"release":"fixture-r3"}', encoding="utf-8")
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "acceptance-input", "entry": "ui_acceptance", "limits": {"shared_workspace": True},
        "workers": {"ui_acceptance": {"use": "ui_acceptance", "can_spawn": []}},
    }, tmp_path, known_tools=set(tools), worker_catalog=load_worker_catalog())
    provider = FakeProvider([
        tool_chunks([("read", {"path": "review-package.json"})]),
        tool_chunks([("report", {"summary": "检视完成", "verdict": "FAIL"})]),
    ])
    runtime = Runtime(definition, provider, tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=Policy(workspace.root).check)
    runtime.start("读取验收清单")
    results = [e["result"] for e in runtime.log.iter_events("tools")
               if e["type"] == "tool_result" and e.get("tool") == "read"]
    assert len(results) == 1 and '"release":"fixture-r3"' in results[0], results


def test_heavy_workers_load_with_extensions() -> None:
    connect_from_config()
    try:
        workflow = WorkflowDef.load(
            ROOT / "examples" / "workflows" / "heavy" / "workflow.json",
            known_tools=known_names(),
            worker_catalog=load_worker_catalog(),
        )
        assert {"frontend_part", "code_reviewer", "ui_acceptance"} <= workflow.workers.keys()
        assert "page_element_screenshot" in workflow.workers["ui_acceptance"].tools
        graph = {"mcp__code_graph__symbols", "mcp__code_graph__imports", "mcp__code_graph__find_symbol"}
        assert graph <= known_names()
        for worker in workflow.workers.values():
            assert graph <= set(worker.tools), worker.name
    finally:
        close_all()


def main() -> int:
    return run("MCP 扩展自检", [
        ("frontend design", test_frontend_design_extension),
        ("code review", test_code_review_extension),
        ("code graph", test_code_graph_extension),
        ("heavy workers", test_heavy_workers_load_with_extensions),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
