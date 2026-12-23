"""A project record opens reports from the exact run and delivery selected."""
from __future__ import annotations

from contextlib import closing
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from forchat.primitives.store import EventLog
from forchat.run_report import write_run_report
from forchat.session_store import SessionStore
from test_server import _manager
from test_workflow_desktop import request, serving


def test_report_menu_preserves_each_delivery_and_published_final(tmp_path):
    manager = _manager(tmp_path)
    run = manager.runs_root / "project-maintenance-history"
    route = f"/runs/{run.name}/reports"
    sessions = SessionStore(manager.runs_root.parent / ".sessions")
    project = sessions.create_project("报告索引")
    session = sessions.create("第一次交付", project["id"], project["name"])
    sessions.attach_run(session["id"], run.name)
    first_summary = ("选中报告时应当能读到原始的完整正文。\n\n" * 20) + "旧版核对结果"
    with closing(EventLog(run)) as log:
        log.append("worker_created", worker_id="lead", template="root")
        log.append("worker_created", worker_id="qa", template="reviewer", parent="lead")
        # Older runs omitted the delivery number.
        log.append("worker_started", worker_id="qa")
        log.append("report", worker_id="qa", report={
            "verdict": "PARTIAL", "summary": first_summary,
            "evidence": ["回归检查的失败断言"], "artifacts": ["checks/qa.md", "../private.txt"],
        })
        log.append("worker_done", worker_id="qa", status="done")
        log.append("worker_created", worker_id="stopped", template="builder", parent="lead")
        log.append("report", worker_id="stopped", report={
            "verdict": "PARTIAL", "summary": "未调用 report", "unresolved": ["worker 结束原因：budget_hard"],
        })

    with serving(manager) as origin:
        def project_run():
            return next(item for item in request(origin, "/workspace")["projects"] if item["id"] == project["id"])["runs"][0]

        initial = request(origin, route)
        assert initial["finalFile"] is None
        first, = initial["stages"]
        assert first["workerId"] == "qa" and first["delivery"] == 1 and first["verdict"] == "PARTIAL"
        assert first["title"] and first["id"]

        with closing(EventLog(run)) as log:
            log.append("worker_followup_requested", worker_id="qa", delivery=2, task="核对修复")
            log.append("worker_followup_started", worker_id="qa", delivery=2)
            log.append("worker_started", worker_id="qa", delivery=2)
            log.append("report_rejected", worker_id="qa", delivery=2, reason="checks")
            log.append("report", worker_id="qa", delivery=2, report={"verdict": "PASS", "summary": "新版本已复验"})
            log.append("worker_done", worker_id="qa", delivery=2, status="done")
            log.append("report", worker_id="lead", report={"verdict": "PASS", "summary": "最终验收通过"})
            log.append("worker_done", worker_id="lead", status="done")
            log.append("run_finished", status="done")

        unpublished = request(origin, route)
        assert unpublished["finalFile"] is None and "finalReport" not in project_run()
        [unpublished_root] = [row for row in unpublished["stages"] if row["workerId"] == "lead"]
        assert "最终验收通过" in request(origin, f"{route}/{unpublished_root['id']}.md", raw=True).decode("utf-8")
        write_run_report(run)
        published = request(origin, route)
        assert published["finalFile"] == "report.md"
        assert project_run()["finalReport"] == {"sha256": published["finalSha256"], "verdict": "PASS"}
        assert all(row["workerId"] != "lead" for row in published["stages"])
        stages = {row["delivery"]: row for row in published["stages"] if row["workerId"] == "qa"}
        assert len([row for row in published["stages"] if row["workerId"] == "qa"]) == 2
        assert stages[1]["id"] == first["id"] != stages[2]["id"]
        assert stages[2]["verdict"] == "PASS"
        for row, expected in [(first, first_summary), (stages[2], "新版本已复验")]:
            with urlopen(f"{origin}{route}/{row['id']}.md", timeout=5) as response:
                assert response.headers.get_content_type() == "text/markdown"
                markdown = response.read().decode("utf-8")
                assert expected in markdown
                if row == first:
                    assert "回归检查的失败断言" in markdown and "checks/qa.md" in markdown
                    assert "../private.txt" not in markdown
        final = request(origin, f"/runs/{run.name}/delivery-files/report.md", raw=True)
        assert "最终验收通过" in final.decode("utf-8")

        with closing(EventLog(run)) as log:
            log.append("run_resumed", goal="追加一项要求")
        resumed = request(origin, route)
        assert resumed["finalFile"] is None
        assert "finalReport" not in project_run()
        assert {row["id"] for row in resumed["stages"]} >= {first["id"], stages[2]["id"]}
        former_root, = [row for row in resumed["stages"] if row["workerId"] == "lead"]
        assert former_root["id"] == unpublished_root["id"]
        assert "最终验收通过" in request(origin, f"{route}/{former_root['id']}.md", raw=True).decode("utf-8")

        with closing(EventLog(run)) as log:
            log.append("report", worker_id="lead", report={"verdict": "PARTIAL", "summary": "仍需修复"})
            log.append("run_finished", status="done")
        assert "finalReport" not in project_run()
        write_run_report(run)
        new_final = project_run()["finalReport"]
        assert new_final["verdict"] == "PARTIAL" and new_final["sha256"] != published["finalSha256"]

        other = manager.runs_root / "project-maintenance-other"
        with closing(EventLog(other)) as log:
            log.append("worker_created", worker_id="qa", template="reviewer")
        other_route = f"/runs/{other.name}/reports"
        assert request(origin, other_route)["stages"] == []
        for path in (f"{other_route}/{first['id']}.md", f"{route}/missing.md",
                     f"{route}/%2e%2e%2freport.md", "/runs/missing/reports"):
            with pytest.raises(HTTPError) as caught:
                request(origin, path)
            assert caught.value.code in (400, 404)
