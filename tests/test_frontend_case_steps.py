import pytest

from forchat.frontend_candidate import validate_plan


@pytest.mark.parametrize(("invalid_step", "message"), [
    ({"type": "evaluate", "script": "() => true", "assert": True}, "evaluate 需要非空 js"),
    ({"type": "evaluate", "js": "() => true", "assert": "true"}, "evaluate.assert 须为布尔值"),
    ({"type": "type", "selector": "input", "value": "search"}, "text 需要"),
    ({"type": "wait", "selector": "main", "timeout": 3000}, "wait 仅支持按 ms"),
    ({"type": "keydown", "key": "Enter"}, "不支持 type='keydown'"),
    ({"type": "screenshot"}, "不支持 type='screenshot'"),
])
def test_candidate_preflight_checks_each_step_with_the_executable_browser_contract(invalid_step, message):
    assertion = {"type": "evaluate", "js": "() => Boolean(document.querySelector('main'))", "assert": True}
    plan = {"configs": ["tsconfig.web.json"], "vite_config": "vite.config.ts", "cases": [
        {"id": "settings-storage-backup", "ready": "main", "expected": "main is visible",
         "steps": [invalid_step, assertion]},
    ]}
    with pytest.raises(ValueError, match=rf"settings-storage-backup 第 1 步：.*{message}"):
        validate_plan(plan)
