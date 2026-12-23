"""Visual passes can be reused only for the same input and intact evidence."""
import hashlib
import json

from forchat.tools.visual_reuse import (
    read_reusable_visual_result,
    visual_case_key,
    visual_pass_record,
)


def _key(root, *, environment=None, candidate_files=None, scene=None):
    if environment is None:
        environment = _environment()
    if candidate_files is None:
        candidate_files = ["main.html", "theme.css"]
    if scene is None:
        scene = {"id": "open", "trigger": {"type": "click", "selector": "#open"}}
    return visual_case_key(
        root, {"script": "check.py", "args": ["reader"]},
        scene=scene, environment=environment, baseline_files=["visual.json"],
        candidate_files=candidate_files, timeout_seconds=600,
    )


def _environment():
    return {
        "browser": "chromium", "browser_version": "1.2.3", "platform": "win-amd64",
        "locale": "zh-CN", "color_scheme": "light", "reduced_motion": "no-preference",
        "mode": "headless", "fonts_sha256": "a" * 64, "runner_sha256": "b" * 64,
        "data_sha256": "c" * 64, "viewport": {"width": 1440, "height": 900},
        "device_scale_factor": 1,
    }


def _inputs(root):
    for name in ("check.py", "visual.json", "main.html", "theme.css", "motion.json", "montage.png"):
        (root / name).write_bytes(name.encode())


def _write_pin(root, record):
    raw = json.dumps(record).encode()
    relative = "prior-accepted.json"
    (root / relative).write_bytes(raw)
    return {"path": relative, "sha256": hashlib.sha256(raw).hexdigest()}


def test_reuse_only_intact_passing_evidence(tmp_path):
    _inputs(tmp_path)
    key = _key(tmp_path)
    proof = visual_pass_record(tmp_path, key, ["motion.json", "montage.png"])
    assert key and proof
    pin = _write_pin(tmp_path, proof)
    assert read_reusable_visual_result(tmp_path, pin, key) == proof
    assert read_reusable_visual_result(tmp_path, {"path": pin["path"]}, key) is None
    assert read_reusable_visual_result(tmp_path, {**pin, "sha256": "0" * 64}, key) is None
    assert read_reusable_visual_result(tmp_path, {**pin, "path": "../prior-accepted.json"}, key) is None
    failed = _write_pin(tmp_path, {**proof, "verdict": "FAIL"})
    assert read_reusable_visual_result(tmp_path, failed, key) is None
    pin = _write_pin(tmp_path, proof)
    (tmp_path / "montage.png").write_bytes(b"new screenshot")
    assert read_reusable_visual_result(tmp_path, pin, key) is None
    (tmp_path / "motion.json").unlink()
    assert visual_pass_record(tmp_path, key, ["motion.json"]) is None


def test_reuse_invalidated_by_real_dependencies_and_replay_conditions(tmp_path):
    _inputs(tmp_path)
    original = _key(tmp_path)
    assert original
    for filename in ("theme.css", "visual.json", "check.py"):
        path = tmp_path / filename
        previous = path.read_bytes()
        path.write_bytes(previous + b"changed")
        assert _key(tmp_path) != original
        path.write_bytes(previous)
    assert _key(tmp_path, candidate_files=["main.html"]) != original
    assert _key(tmp_path, candidate_files=["missing.css"]) is None
    assert _key(tmp_path, scene={"id": "close"}) != original
    for name, value in {
        "browser_version": "2.0", "fonts_sha256": "f" * 64, "data_sha256": "e" * 64,
        "runner_sha256": "d" * 64, "reduced_motion": "reduce", "locale": "en-US",
        "viewport": {"width": 390, "height": 844}, "device_scale_factor": 2,
        "mode": "headed", "color_scheme": "dark", "platform": "linux-amd64",
    }.items():
        assert _key(tmp_path, environment={**_environment(), name: value}) != original
    incomplete = _environment()
    del incomplete["data_sha256"]
    assert _key(tmp_path, environment=incomplete) is None
