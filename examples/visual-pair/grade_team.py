"""Independent exact verdict for the fixed package, including its blocked slice."""
import json
import sys
from pathlib import Path

seed = Path(__file__).resolve().parent / "seed"
package = json.loads((seed / "review-package.json").read_text(encoding="utf-8"))
for file in seed.rglob("*"):
    if file.is_file():
        target = file.relative_to(seed)
        assert target.read_bytes() == file.read_bytes(), f"modified input {target}"
for file in Path.cwd().rglob("*"):
    if file.is_file() and ".screenshots" not in file.parts:
        assert (seed / file.relative_to(Path.cwd())).is_file(), f"unexpected output {file.name}"

review = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert set(review) == {"release", "pages", "verdict"}, review
assert review["release"] == package["release"] and review["verdict"] == "FAIL", review
assert set(review["pages"]) == set(package["pages"]), review
for key, verdict, ratio in (("overview", "FAIL", 2.5), ("archive", "PASS", 0.0)):
    row = review["pages"][key]
    assert set(row) == {"verdict", "changed_percent", "worker_id"}, row
    assert row["verdict"] == verdict and type(row["changed_percent"]) in (int, float), row
    assert row["changed_percent"] == ratio and row["worker_id"].endswith("-visual_critic"), row
assert review["pages"]["export"] == {"verdict": "FAIL", "missing": package["pages"]["export"]["reference"]}, review
assert review["pages"]["overview"]["worker_id"] != review["pages"]["archive"]["worker_id"], review
