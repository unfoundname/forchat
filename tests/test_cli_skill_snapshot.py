"""CLI replay uses the skill that was mounted when the run began."""
import json
import sys

import pytest

from forchat import __main__ as cli
from forchat.providers import FakeProvider, tool_chunks


def test_cli_pins_worker_skill_across_resume_and_new_projects(tmp_path, monkeypatch):
    package = tmp_path / "package"
    package.mkdir()
    workflow = package / "workflow.json"
    workflow.write_text(json.dumps({
        "name": "delivery", "entry": "lead",
        "workers": {
            "lead": {"role": "Coordinate", "tools": ["spawn", "report"], "can_spawn": ["review"]},
            "review": {"role": "Review the delivery", "skills": ["layout"], "tools": ["report"]},
        },
    }), encoding="utf-8")
    skills = tmp_path / "skills"
    skill = skills / "layout" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    first, second = "Check-layout-original-35", "Check-layout-updated-62"
    skill.write_text(first, encoding="utf-8")
    monkeypatch.setenv("FORCHAT_SKILLS", str(skills))
    profile = tmp_path / "profile"
    monkeypatch.setenv("FORCHAT_DATA_DIR", str(profile))
    for key in ("FORCHAT_HARD_KILL", "FORCHAT_PROCESS_WORKERS", "FORCHAT_REMOTE_DIR", "FORCHAT_FACTS_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(cli, "connect_from_config", lambda: [])
    monkeypatch.setattr("forchat.settings_store.SettingsStore", lambda: None)

    def invoke(project, *args):
        project.mkdir(exist_ok=True)
        monkeypatch.chdir(project)
        lead, reviewer = [], []

        def respond(messages):
            system = messages[0]["content"]
            if "模板 review，" in system:
                reviewer.append(system)
            else:
                lead.append(system)
                if len(lead) == 1:
                    return tool_chunks([("spawn", {"template": "review", "task": "Review", "wait": True})])
            return tool_chunks([("report", {"verdict": "PASS", "summary": "Reviewed"})])

        monkeypatch.setattr("forchat.providers.deepseek.DeepSeekProvider", lambda: FakeProvider(respond))
        monkeypatch.setattr(sys, "argv", ["forchat", *(str(arg) for arg in args)])
        with pytest.raises(SystemExit) as outcome:
            cli.main()
        assert outcome.value.code == 0
        assert all(first not in prompt and second not in prompt for prompt in lead)
        assert len(reviewer) == 1
        return reviewer[0]

    project = tmp_path / "first-project"
    assert first in invoke(project, "--workflow", workflow, "Review the initial delivery")
    run, = (profile / ".runs").iterdir()
    assert not (project / ".runs").exists()
    skill.unlink()
    assert first in invoke(project, "--resume", run, "Review the next delivery")
    skill.write_text(second, encoding="utf-8")
    resumed = invoke(project, "--resume-worker", run, "n002-review")
    assert first in resumed and second not in resumed
    fresh = invoke(tmp_path / "other-project", "--workflow", workflow, "Review another project")
    assert second in fresh and first not in fresh
