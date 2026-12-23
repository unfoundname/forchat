"""Frozen media preference and release evidence use bounded, real browser input."""
import pytest

from forchat.frontend_candidate import supplemental_plan
from forchat.frontend_probe import validate_probe
from test_frontend_candidate_verification import frozen_browser  # noqa: F401 - pytest fixture


@pytest.mark.parametrize("fields", [
    {"reduced_motion": "system"},
    {"pointer_release": True, "selectors": ["button"]},
    {"pointer_down": "button", "pointer_release": "true", "selectors": ["button"]},
    {"steps": [{"type": "pointer_release"}]},
])
def test_rejects_unsupported_media_preferences_and_pointer_sequences(fields):
    with pytest.raises(ValueError):
        validate_probe({"base_case_id": "calls", **fields})


def test_probe_observes_media_before_start_and_trusted_release_in_same_gesture(tmp_path, frozen_browser):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("""
        <main id="panel">
          <button id="target" onclick="this.dataset.activated = 'yes'">Action</button>
          <button id="navigates" onclick="location.hash='#/moved'">Navigate</button>
        </main>
        <script>
          panel.dataset.initialReduce = String(matchMedia('(prefers-reduced-motion: reduce)').matches);
        </script>
        <style>
          #target { animation: pulse 1s infinite; transition: background-color 0.2s; }
          #target:active { transform: scale(.98); }
          @keyframes pulse { 50% { opacity: .6; } }
          @media (prefers-reduced-motion: reduce) { #target { animation: none; transition: none; } }
        </style>
    """, encoding="utf8")
    preferences = ("reduce", "no-preference", "escape")
    plan = {"configs": ["tsconfig.json"], "vite_config": "vite.config.ts",
            "cases": [{"id": name, "route": "#/calls", "ready": "main"} for name in preferences]}
    binding = {"coverage": "declared_suite", "plan": plan}
    probes = [
        {"base_case_id": preference, "reduced_motion": preference,
         "pointer_down": "#target", "pointer_release": True,
         "selectors": ["main[data-initial-reduce=true]", "#target", "#target:active", "#target[data-activated=yes]"],
         "computed_styles": ["animation-name", "animation-duration", "transition-duration", "transform"]}
        for preference in preferences[:2]
    ]
    probes.append({"base_case_id": "escape", "pointer_down": "#navigates", "pointer_release": True,
                   "selectors": ["#navigates:active"]})
    rows = []
    cases = [supplemental_plan(binding, probe)["cases"][0] for probe in probes]
    frozen_browser.verify_pages(dist, cases, tmp_path, rows, keep_route=True)
    for row, preference in zip(rows[:2], preferences[:2], strict=True):
        reduce = preference == "reduce"
        assert row["passed"], row.get("actual")
        assert row["reduced_motion"] == {"requested": preference, "matches_reduce": reduce}
        observation = row["steps"][-1]
        assert observation["pointer_down"]["trusted_down"]
        assert not observation["pointer_down"]["pointer_up_seen"] and not observation["pointer_down"]["click_seen"]
        pressed = observation["value"]
        assert pressed["main[data-initial-reduce=true]"]["count"] == int(reduce)
        assert pressed["#target:active"]["count"] == 1 and pressed["#target[data-activated=yes]"]["count"] == 0
        assert pressed["#target"]["computed_styles"]["transform"] != "none"
        released = observation["pointer_release"]
        assert released["trusted_up"] and released["click_seen"] and released["trusted_click"]
        style = released["value"]["#target"]["computed_styles"]
        assert style == {"animation-name": "none" if reduce else "pulse",
                         "animation-duration": "0s" if reduce else "1s",
                         "transition-duration": "0s" if reduce else "0.2s", "transform": "none"}
        assert released["value"]["#target:active"]["count"] == 0
        assert released["value"]["#target[data-activated=yes]"]["count"] == 1
        assert row["screenshot_state"] == "pointer_release" and (tmp_path / row["screenshot"]).is_file()
    assert not rows[2]["passed"] and "离开冻结路由" in rows[2]["actual"] and "screenshot" not in rows[2]
