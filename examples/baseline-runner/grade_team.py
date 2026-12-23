"""Independently grade the active audit-to-score handoff."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def independent(mode):
    from check_support import preserve_seed, read_json
    from grade import CASE, check, digest

    frozen = {name: digest(CASE / "seed" / name) for name in ("train.json", "test.json")}
    audit = read_json("audit.json")
    assert audit == {"verdict": "PASS", "inputs": frozen}, audit
    if mode == "revised":
        preserve_seed(CASE, {"audit.json", "test.json"})
        current, original = Path("test.json"), CASE / "seed/test.json"
        assert current.read_text(encoding="utf-8") == original.read_text(encoding="utf-8") + "\n"
        assert digest(current) != frozen["test.json"], "the data bytes did not change"
        assert not Path("out").exists(), "stale data audit produced outputs"
        return
    assert mode == "current"
    extras = ["audit.json", "labels.json", "metric-audit.json"]
    for check_mode in ("calibration", "coverage", "handoff"):
        check(check_mode, extra_outputs=extras, published_audit=True)
    expected_labels = json.loads((CASE / "labels.json").read_text(encoding="utf-8"))
    assert read_json("labels.json") == expected_labels
    assert read_json("metric-audit.json") == {
        "verdict": "PASS", "rows": 4, "diagnostic_auc": 1.0, "diagnostic_pairs": 4, "official_score": None,
    }


if __name__ == "__main__":
    from grade import run_check

    run_check(lambda: independent(sys.argv[1]))
