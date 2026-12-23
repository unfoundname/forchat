"""Desktop authoring endpoints exercise the same runtime and independent checks."""
from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from forchat import session_http
from forchat.providers import FakeProvider, tool_chunks
from forchat.server import RunManager, _default_manager, _make_handler
from forchat.workflow_lab import CASE_LIBRARY
from forchat.workflow_registry import WorkflowRegistry

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def lab_server(root, provider_factory, monkeypatch):
    registry = WorkflowRegistry(ROOT / "examples/workflows", root / "drafts", root / "state.json")
    monkeypatch.setattr(session_http, "_REGISTRY", registry)
    manager = RunManager(root / "runs", registry.builtin_root, provider_factory, rate_limit_per_min=0)
    with serving(manager) as origin:
        yield origin


@contextmanager
def serving(manager):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(manager))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield origin
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        server.RequestHandlerClass.stop_triggers()


def request(origin, path, data=None, *, raw=False):
    args = {"data": json.dumps(data, ensure_ascii=False).encode("utf-8"),
            "headers": {"Content-Type": "application/json"}} if data is not None else {}
    with urlopen(Request(origin + path, **args), timeout=10) as response:
        body = response.read()
        return body if raw else json.loads(body)


def finished(origin, base, job):
    path = f"{base}/evaluations/{job['id']}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        result = request(origin, path)
        if result["job"]["status"] != "running":
            return result
        time.sleep(0.05)
    raise AssertionError("evaluation did not finish")


def _report(verdict):
    return ("report", {"verdict": verdict, "summary": "deterministic test response"})


def test_desktop_install_and_run_share_the_active_workspace(tmp_path, monkeypatch):
    from test_server import _wait_done

    from forchat.scaffold import init_project

    monkeypatch.chdir(tmp_path)
    workflow = "local-agent"
    profile = tmp_path / "profile"
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(profile))
    monkeypatch.setattr("forchat.workflow_registry.BUILTIN_WORKFLOWS", tmp_path / "examples" / "workflows")
    source = tmp_path / "source"
    init_project(source, workflow_id=workflow, name="Local agent")
    init_project(tmp_path / "examples" / "workflows" / workflow, workflow_id=workflow, name="Bundled agent")
    manager = _default_manager()
    manager.provider_factory = lambda: FakeProvider([tool_chunks([_report("PASS")])])
    with serving(manager) as origin:
        builtin, = request(origin, "/workflows")["workflows"]
        assert builtin["name"] == "Bundled agent"
        installed = request(origin, "/workflows/install", {"source": str(source)})
        package = profile / "workflows" / workflow
        assert Path(installed["path"]) == package
        assert manager.workflow_path(workflow) == package / "workflow.json"
        request(origin, f"/workflows/{workflow}/enable", {})
        assert (profile / "workflow-state.json").is_file()
        assert not (tmp_path / ".forchat").exists()
        run = request(origin, f"/workflows/{workflow}/run", {"goal": "Report readiness."})
        assert _wait_done(manager, run["id"])["status"] == "done"


def test_desktop_draft_and_worker_evidence_including_failed_repair(tmp_path, monkeypatch):
    output = [None]

    def respond(_):
        calls = [("write_file", {"path": "result.txt", "content": output[0]})] if output[0] else []
        return tool_chunks([*calls, _report("PASS")])

    with lab_server(tmp_path, lambda: FakeProvider(respond), monkeypatch) as origin:
        draft = request(origin, "/workflows/create", {"id": "lab-demo", "name": "演示",
                                                     "requirement": "保留交付清单"})
        assert draft["draft"] and not draft["enabled"]
        base = "/workflows/lab-demo"
        from unittest.mock import patch
        with patch("forchat.workflow_lab.WorkflowLab._tools", side_effect=AssertionError("loaded tools")):
            assert request(origin, base + "/evaluations") == {"jobs":[]}
        definition = request(origin, base + "/definition")
        assert "保留交付清单" in definition["workers"][definition["entry"]]["role"]
        source = request(origin, "/workflows/project-delivery/definition")
        fork = request(origin, "/workflows/create", {"id": "team-copy", "name": "团队工作流",
                       "source_id": "project-delivery", "requirement": "交付审查明细"})
        forked = request(origin, "/workflows/team-copy/definition")
        assert fork["draft"] and not fork["enabled"]
        assert forked["workers"].keys() == source["workers"].keys()
        assert forked["workers"]["verification"] == source["workers"]["verification"]
        assert forked["workers"]["lead"]["role"].startswith(source["workers"]["lead"]["role"])
        assert "交付审查明细" in forked["workers"]["lead"]["role"]
        assert request(origin, base + "/validation")["workers"][0]["cases"][0]["id"] == "hello-artifact"
        options = {"mode": "worker", "worker": "root", "case": "hello-artifact"}
        before = finished(origin, base, request(origin, base + "/evaluations", options))
        assert before["job"]["status"] == "failed"
        history = request(origin, base + "/evaluations")["jobs"]
        assert [job["id"] for job in history] == [before["job"]["id"]]
        assert "report_path" not in history[0]
        failed = finished(origin, base, request(origin, base + "/evaluations",
                                              {**options, "baseline": before["job"]["id"]}))
        assert failed["job"]["status"] == "no_progress"
        assert failed["stages"][0]["attempts"][0]["checks"]["checks"][0]["status"] == "fail"
        output[0] = "hello\n"
        after = finished(origin, base, request(origin, base + "/evaluations",
                                             {**options, "baseline": failed["job"]["id"]}))
        attempt = after["stages"][0]["attempts"][0]
        assert after["job"]["status"] == "passed"
        assert attempt["input"]["files"][0]["path"] == "input.txt"
        assert attempt["previous_checks"][0]["status"] == "fail"
        assert attempt["checks"]["checks"][0]["status"] == "pass"
        assert attempt["files"][0]["preview"].splitlines() == ["hello"]
        download = request(origin, f"{base}/evaluations/{after['job']['id']}/files/0/0/0", raw=True)
        assert download == attempt["files"][0]["preview"].encode("utf-8")
        try:
            request(origin, f"/workflows/minimal/evaluations/{after['job']['id']}/files/0/0/0", raw=True)
        except HTTPError as exc:
            assert exc.code == 404
        else:
            raise AssertionError("a job file must not be visible under a different workflow")


def test_desktop_reuses_delivery_templates_and_preserves_blocker(tmp_path, monkeypatch):
    from forchat.isolation import workspace

    def fixture(name):
        return json.loads((CASE_LIBRARY / name / "reference.json").read_text(encoding="utf-8"))["writes"]

    assembly, unit_review, team, close, close_pass = map(
        fixture, ("delivery-integrator", "false-acceptance", "delivery-team", "delivery-closer",
                  "delivery-closer-ready"))
    missing, conflict, versioned = map(
        fixture, ("delivery-integrator-missing", "delivery-integrator-conflict", "reviewer-versioned"),
    )

    def respond(messages):
        system = messages[0]["content"]
        name = re.search(r"模板 (\w+)，", system)[1]
        if name == "root":
            if not any(message["role"] == "tool" for message in messages):
                return tool_chunks([("spawn", {"template": child, "task": "team case", "wait": True})
                                    for child in ("delivery_integrator", "reviewer", "delivery_closer")])
            return tool_chunks([_report("FAIL")])
        if name == "reviewer":
            calls = []
            if (workspace() / "checks/verify.py").is_file():
                content = versioned["review.json"]
                verdict = "PASS"
                calls.append(("run_checks", {"checks": [{"script": "checks/verify.py"}],
                                              "candidate_files": ["candidate.json", "formatter.py"]}))
            else:
                content = (team if "team case" in system else unit_review)["review.json"]
                verdict = "FAIL"
            command = ["python", "-c", f"from pathlib import Path; Path('review.json').write_text({content!r}, encoding='utf-8')"]
            return tool_chunks([*calls, ("bash", {"command": command}), _report(verdict)])
        if name == "delivery_integrator":
            build = json.loads((workspace() / "manifest.json").read_text(encoding="utf-8"))["candidate"]
            files, verdict = {"build-10": (missing, "FAIL"), "build-11": (conflict, "FAIL")}.get(
                build, (assembly, "PASS"),
            )
        else:
            candidate = json.loads((workspace() / "candidate.json").read_text(encoding="utf-8"))["candidate"]
            files, verdict = (close_pass, "PASS") if candidate == "build-8" else (close, "FAIL")
        return tool_chunks([*[("write_file", {"path": path, "content": content}) for path, content in files.items()],
                            _report(verdict)])

    with lab_server(tmp_path, lambda: FakeProvider(respond), monkeypatch) as origin:
        reusable = request(origin, "/workflows/reusable-workers")["workers"]
        assert {"reviewer", "delivery_integrator", "delivery_closer"} <= {row["name"] for row in reusable}
        historical = request(origin, "/workflows/heavy/validation")
        assert not historical["package_ready"]
        assert any(worker["name"] == "project_slice" and worker["cases"] for worker in historical["workers"])
        custom = request(origin, "/workflows/create", {"id": "reuse-demo", "name": "复用", "reuse": ["fixer"]})
        custom_root = Path(custom["path"])
        config = json.loads((custom_root / "workflow.json").read_text(encoding="utf-8"))
        assert config["workers"]["fixer"] == {"use": "fixer"}
        assert request(origin, "/workflows/reuse-demo/validation")["package_ready"]
        draft = request(origin, "/workflows/create", {"id": "delivery", "name": "收口演示", "preset": "delivery"})
        raw = json.loads((Path(draft["path"]) / "workflow.json").read_text(encoding="utf-8"))
        assert raw["workers"]["delivery_closer"] == {"use": "delivery_closer"}
        base = "/workflows/delivery"
        assert request(origin, base + "/validation")["package_ready"]
        result = finished(origin, base, request(origin, base + "/evaluations", {"mode": "package"}))
        assert result["job"]["status"] == "passed", result
        assert len(result["stages"]) == 4
        integrator = next(stage for stage in result["stages"] if stage["name"] == "delivery_integrator")
        assert [(attempt["fixture_id"], attempt["worker"]["report"]["verdict"])
                for attempt in integrator["attempts"]] == [
            ("delivery-integrator", "PASS"),
            ("delivery-integrator-missing", "FAIL"),
            ("delivery-integrator-conflict", "FAIL"),
        ]
        reviewer = next(stage for stage in result["stages"] if stage["name"] == "reviewer")
        assert reviewer["attempts"][-1]["fixture_id"] == "reviewer-versioned"
        assert all(check["status"] == "pass" for check in reviewer["attempts"][-1]["runtime_checks"])
        closer = next(stage for stage in result["stages"] if stage["name"] == "delivery_closer")
        assert [attempt["fixture_id"] for attempt in closer["attempts"]] == ["delivery-closer", "delivery-closer-ready"]
        assert result["stages"][-1]["attempts"][0]["worker"]["report"]["verdict"] == "FAIL"
        assert all(stage["scope"] == "offline_runner_validation" for stage in result["stages"])
