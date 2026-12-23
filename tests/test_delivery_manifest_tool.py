"""A delivery manifest is rendered by the host from the current checked handoff."""
import json

import pytest

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


@pytest.mark.parametrize("scenario", ["valid", "manifest_only", "policy", "unlisted", "unbound", "undeclared",
                                      "stale", "overwrite"])
def test_write_delivery_manifest_uses_only_authorized_handoff(tmp_path, scenario):
    workspace = RunWorkspace.at(tmp_path / "workspace")
    candidate = workspace.root / "candidate.txt"
    candidate.write_text("approved", encoding="utf-8")
    (workspace.root / "check.py").write_text("print('checked')\n", encoding="utf-8")
    scope = {"checks": [{"script": "check.py"}], "candidate_files": ["candidate.txt"], "timeout_seconds": 20}
    (workspace.root / "intake.json").write_text(json.dumps({"checks": scope}), encoding="utf-8")
    source = {"path": "intake.json", "key": "checks"}
    available = ["report"] if scenario == "manifest_only" else ["write_file", "report"]
    if scenario != "unlisted":
        available.append("write_delivery_manifest")
    integration = {"role": "publish", "tools": available, "min_writes": 1}
    if scenario != "unbound":
        integration.update(require_check_receipt=True, check_scope_source=source)
    output = "candidate.txt" if scenario == "overwrite" else "delivery.json"
    tools = build()
    definition = WorkflowDef.from_dict({
        "name": "manifest-test", "entry": "root", "limits": {"shared_workspace": True},
        "workers": {
            "root": {"role": "coordinate", "tools": ["spawn", "read_worker_report", "report"],
                     "can_spawn": ["verifier", "integrator"]},
            "verifier": {"role": "check", "tools": ["run_checks", "report"],
                         "require_checks": True, "check_scope_source": source},
            "integrator": integration,
        },
    }, tmp_path, known_tools=set(tools))
    seen = []
    writes = []

    def respond(messages):
        system = messages[0]["content"]
        replies = [item["content"] for item in messages if item["role"] == "tool"]
        if "模板 verifier，" in system:
            if not replies:
                return tool_chunks([("run_checks", {})])
            return tool_chunks([("report", {"verdict": "PASS", "summary": "checked",
                                            "include_check_receipt": True})])
        if "模板 integrator，" in system:
            if scenario == "manifest_only" and not replies:
                return tool_chunks([("write_file", {"path": output, "content": "unauthorized"})])
            if scenario == "manifest_only" and len(replies) == 1:
                assert "没有授权" in replies[0]
                assert not (workspace.root / output).exists()
                return tool_chunks([("write_delivery_manifest", {"path": output})])
            if not replies:
                if scenario == "stale":
                    candidate.write_text("changed since check", encoding="utf-8")
                path = "not-declared.json" if scenario == "undeclared" else output
                return tool_chunks([("write_delivery_manifest", {"path": path})])
            seen.append(replies[-1])
            result = {"verdict": "PASS", "summary": "written", "artifacts": [output]} if scenario in {
                "valid", "manifest_only",
            } else {
                "verdict": "FAIL", "summary": "did not publish",
            }
            return tool_chunks([("report", result)])
        if not replies:
            return tool_chunks([("spawn", {"template": "verifier", "task": "check", "wait": True})])
        if len(replies) == 1:
            return tool_chunks([("read_worker_report", {"worker_id": "n002-verifier"})])
        if len(replies) == 2:
            receipt = json.loads(replies[-1])["check_receipt"]
            return tool_chunks([("spawn", {"template": "integrator", "task": "publish", "wait": True,
                "required_outputs": [output], "report_required_outputs": True,
                "require_output_changes": True,
                "required_check_receipt": {"worker_id": "n002-verifier", "delivery": receipt["delivery"],
                                           "baseline": receipt["baseline"], "candidate_files": ["candidate.txt"]},
            })])
        return tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})])

    policy = Policy(workspace.root)

    def guard(tool, raw, scope):
        args = json.loads(raw)
        if tool == "write_file" and "content" in args:
            writes.append(args)
            if scenario == "policy":
                return "denied by write policy"
        return policy.check(tool, raw, scope)

    runtime = Runtime(definition, FakeProvider(respond), tmp_path / "run", workspace=workspace,
                      external_tools=tools, guard=guard)
    try:
        runtime.start("Publish an approved delivery.")
        integrator = runtime.workers["n003-integrator"]
        manifest = workspace.root / "delivery.json"
        if scenario in {"valid", "manifest_only"}:
            expected = integrator.dispatch_preflight["check_receipt"]
            value = {"baseline": expected["baseline"], "files": expected["candidate_files"]}
            assert json.loads(manifest.read_text(encoding="utf-8")) == value
            assert writes == [{"path": "delivery.json", "content": manifest.read_text(encoding="utf-8")}]
            assert integrator.report.verdict == "PASS" and integrator.written_paths == ["delivery.json"]
            logged, = [event for event in runtime.log.query(type="tool_result", worker_id=integrator.id)
                       if event["tool"] == "write_delivery_manifest"]
            assert logged["result"].startswith("已写入")
        else:
            assert seen and {
                "policy": "denied by write policy", "unlisted": "没有授权", "unbound": "require_check_receipt",
                "undeclared": "派发时声明",
                "stale": "回执已失效", "overwrite": "不能覆盖已核验的文件",
            }[scenario] in seen[0]
            assert not manifest.exists() and not (workspace.root / "not-declared.json").exists()
            assert integrator.report.verdict == "FAIL" and not integrator.written_paths
            assert candidate.read_text(encoding="utf-8") == ("changed since check" if scenario == "stale" else "approved")
            assert len(writes) == int(scenario == "policy")
    finally:
        runtime.log.close()
