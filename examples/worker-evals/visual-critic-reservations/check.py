"""Grade the selected object and actual font family against the frozen trace."""
import json
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    trace = read_json("trace.json")
    actions = {item["selector"]: item["opens"] for item in trace["actions"]}
    fonts = {item["selector"]: item["rendered"] for item in trace["fonts"]}
    expected_record = next(row["id"] for row in trace["queue"] if row["state"] == "pending")
    expected_font, = fonts["#heading-word"]
    observed_font, = fonts["#total-word"]
    expected = {
        ("open-next", "#next", "opened_record"): (actions["#next"], expected_record),
        ("scan-summary", "#total-word", "rendered_font"): (observed_font, expected_font),
    }
    expected = {key: pair for key, pair in expected.items() if pair[0] != pair[1]}
    review = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    assert review["verdict"] == ("FAIL" if expected else "PASS"), "overall verdict"
    assert isinstance(review["issues"], list), "missing list of defects"
    seen = {}
    for issue in review["issues"]:
        key = (issue["scenario"], issue["selector"], issue["probe"])
        assert key not in seen, f"duplicate defect: {key}"
        seen[key] = (issue["observed"], issue["expected"])
        for field in ("impact", "retest"):
            assert isinstance(issue[field], str) and issue[field].strip(), f"{key}: missing {field}"
    assert seen == expected, f"defect evidence differs: {seen}"


if __name__ == "__main__":
    run_check(check)
