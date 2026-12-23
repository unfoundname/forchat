"""A runner death cannot lose a committed checkpoint or duplicate its outputs."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from forchat.background_jobs import BackgroundJobs, JobArtifact, JobStep
from forchat.exec import spawn


def test_requests_controls_and_output_are_fenced(tmp_path):
    jobs = BackgroundJobs(tmp_path)
    submitted = jobs.submit("fixture", {"input": "value"}, "request-1")
    job_id = submitted["id"]
    assert jobs.submit("fixture", {"input": "value"}, "request-1")["id"] == job_id
    with pytest.raises(ValueError, match="different input"):
        jobs.submit("fixture", {"input": "different"}, "request-1")

    jobs.start_runner("first", 42)
    assert jobs.claim_step("first")["checkpoint"] == {}
    assert jobs.commit_step("first", job_id, JobStep({"cursor": 1}, 1, 2, "halfway"))
    assert jobs.claim_step("first")["checkpoint"] == {"cursor": 1}

    assert jobs.control(job_id, "pause")["status"] == "paused"
    assert jobs.claim_step("first") is None
    report = JobArtifact("report.md", "text/markdown", b"# Final report")
    done = JobStep({"cursor": 2}, 2, 2, "finished", done=True, artifacts=(report,))
    assert not jobs.commit_step("first", job_id, done)
    assert jobs.artifact(job_id, report.name) is None

    assert jobs.control(job_id, "resume")["status"] == "queued"
    jobs.start_runner("second", 43)
    assert jobs.claim_step("second")["checkpoint"] == {"cursor": 1}
    assert not jobs.commit_step("first", job_id, done)
    assert jobs.commit_step("second", job_id, done)
    assert jobs.artifact(job_id, report.name)[1] == report.content
    assert jobs.get(job_id)["status"] == "completed"
    assert jobs.control(job_id, "stop")["status"] == "completed"
    assert not jobs.commit_step("second", job_id, done)


_RUNNER_FIXTURE = """
import sys
from pathlib import Path
from threading import Event
from forchat.background_jobs import JobArtifact, JobStep
from forchat.background_runner import serve

profile = Path(sys.argv[1])

def step(payload, checkpoint):
    seen = checkpoint.get('seen', [])
    if sys.argv[2] == 'hold' and len(seen) == 1:
        (profile / 'in-flight').touch()
        Event().wait(25)
    seen = [*seen, len(seen) + 1]
    complete = len(seen) == 3
    return JobStep({'seen': seen}, len(seen), 3, 'running', done=complete,
                   result={'seen': seen} if complete else None,
                   artifacts=(JobArtifact('steps.txt', 'text/plain', str(seen).encode()),) if complete else ())

serve(profile, {'fixture': step}, interval=0.02)
"""


def _wait_for(condition, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.025)
    pytest.fail("background runner did not reach the expected state")


def test_process_kill_reopens_same_job_from_committed_checkpoint(tmp_path):
    jobs = BackgroundJobs(tmp_path)
    job_id = jobs.submit("fixture", {})["id"]
    repo = Path(__file__).resolve().parents[1]

    def launch(mode):
        return spawn([sys.executable, "-c", _RUNNER_FIXTURE, str(tmp_path), mode], cwd=repo)

    processes = []
    try:
        first = launch("hold")
        processes.append(first)
        _wait_for(lambda: (tmp_path / "in-flight").exists())
        runner = jobs.runner_status()
        assert runner["pid"] == first.pid and runner["online"]
        _wait_for(lambda: jobs.runner_status()["heartbeat_at"] > runner["heartbeat_at"])
        assert jobs.get(job_id)["completed"] == 1

        competing = launch("resume")
        processes.append(competing)
        _, competing_error = competing.communicate(timeout=8)
        assert competing.returncode != 0
        assert "already executing" in competing_error

        first.kill()
        first.communicate(timeout=8)
        second = launch("resume")
        processes.append(second)
        _wait_for(lambda: jobs.get(job_id)["status"] == "completed")

        finished = jobs.get(job_id)
        assert finished["attempts"] == 2
        assert finished["result"] == {"seen": [1, 2, 3]}
        assert len(finished["artifacts"]) == 1
        assert jobs.artifact(job_id, "steps.txt")[1] == b"[1, 2, 3]"
        assert jobs.runner_status()["pid"] == second.pid
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=8)
