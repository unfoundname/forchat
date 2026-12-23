"""Windows jobs are assigned before the child can perform any work."""
import subprocess
import sys

import pytest

from forchat import exec as exec_mod
from forchat.memory_job import MemoryJobError, close, create_run_job


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object admission")
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("failure", [None, "assignment", "resumption"])
def test_windows_child_waits_for_job_assignment(tmp_path, monkeypatch, shared, failure):
    marker = tmp_path / "started"
    command = [sys.executable, "-c", "from pathlib import Path; Path('started').touch()"]
    job = create_run_job(128) if shared else None
    install_name = "assign_memory_job" if shared else "_windows_memory_job"
    error_type = MemoryJobError if shared else exec_mod.MemoryQuotaError
    install = getattr(exec_mod, install_name)
    popen = subprocess.Popen
    children = []

    def observe_child(*args, **kwargs):
        child = popen(*args, **kwargs)
        children.append(child)
        return child

    def verify_not_started(*args):
        with pytest.raises(subprocess.TimeoutExpired):
            children[0].wait(timeout=0.4)
        assert not marker.exists()
        if failure == "assignment":
            raise error_type("quota rejected")
        return install(*args)

    monkeypatch.setattr(exec_mod.subprocess, "Popen", observe_child)
    monkeypatch.setattr(exec_mod, install_name, verify_not_started)
    if failure == "resumption":
        def reject_thread(pid):
            raise MemoryJobError("quota rejected during thread admission")

        monkeypatch.setattr(exec_mod, "resume_initial_thread", reject_thread)
    try:
        if failure:
            with pytest.raises(error_type, match="quota rejected"):
                exec_mod.spawn(command, cwd=tmp_path, memory_mb=128, run_job=job)
            assert children[0].poll() is not None and not marker.exists()
        else:
            child = exec_mod.spawn(command, cwd=tmp_path, memory_mb=128, run_job=job)
            child.communicate(timeout=5)
            assert child.returncode == 0 and marker.is_file()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            for pipe in (child.stdin, child.stdout, child.stderr):
                if pipe is not None:
                    pipe.close()
            exec_mod.release(child)
        close(job)
