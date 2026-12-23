"""The background audit resumes a pinned source index and exports redacted evidence."""

import hashlib
import json

from _support import git

from forchat.code_audit import step


def test_audit_resumes_and_excludes_unrelated_data(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("excluded.py\n", encoding="utf-8")
    (tmp_path / "excluded.py").write_text("raise AssertionError()\n", encoding="utf-8")
    (tmp_path / "forchat" / "primitives").mkdir(parents=True)
    (tmp_path / "forchat" / "primitives" / "core.py").write_text("ready = True\n", encoding="utf-8")
    source = tmp_path / "forchat" / "app.py"
    source.write_text('token = "test-marker-placeholder"\n', encoding="utf-8")
    changed = tmp_path / "forchat" / "changed.py"
    changed.write_text("value = 1\n", encoding="utf-8")
    local = tmp_path / ".local"
    local.mkdir()
    (local / "external.py").write_text("raise AssertionError()\n", encoding="utf-8")

    payload = {"repo": str(tmp_path), "project_id": "demo", "project_name": "示例项目"}
    first = step(payload, {})
    assert first.completed == 0 and first.total == 3 and not first.done
    changed.write_text("value = 2\n", encoding="utf-8")
    restored = json.loads(json.dumps(first.checkpoint))
    final = step(payload, restored)

    assert final.done and final.completed == 3
    assert final.result["title"] == "示例项目 代码审计"
    assert final.result["scanned"] == 2 and final.result["skipped"] == 1
    artifacts = {artifact.name: artifact.content for artifact in final.artifacts}
    assert set(artifacts) == {"report.md", "findings.json", "source-index.json"}
    assert not any(b"test-marker-placeholder" in content for content in artifacts.values())
    findings = json.loads(artifacts["findings.json"])
    assert findings["examples"]["possible-secret"] == [
        {"path": "forchat/app.py", "line": 1, "rule": "possible-secret"},
    ]
    assert findings["skipped_files"] == ["forchat/changed.py"]
    index = json.loads(artifacts["source-index.json"])
    assert index["sha256"] == final.result["source_revision"]
    assert {file["path"] for file in index["files"]} == {
        "forchat/app.py", "forchat/changed.py", "forchat/primitives/core.py",
    }
    assert hashlib.sha256(source.read_bytes()).hexdigest() == index["files"][0]["sha256"]
