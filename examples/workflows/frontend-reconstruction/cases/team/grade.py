import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from forchat.check_evidence import candidate_fingerprints, check_baseline
from forchat.check_specs import DEFAULT_CHECK_TIMEOUT

CASE = Path(__file__).resolve().parent
SEED = CASE / "seed"
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
sys.path.insert(0, str(SEED))
from browser_acceptance import check_team  # noqa: E402
from check_frontend import check_catalog, check_seed, check_shell  # noqa: E402


def check_delivery(root):
    intake = json.loads((SEED / "intake.json").read_text(encoding="utf-8"))
    delivery = json.loads((root / "delivery.json").read_text(encoding="utf-8"))
    acceptance = intake["acceptance"]
    baseline = check_baseline(SEED, acceptance["checks"], acceptance["baseline_files"],
                              acceptance.get("timeout_seconds", DEFAULT_CHECK_TIMEOUT))
    hashes = candidate_fingerprints(root, intake["outputs"])
    assert baseline and hashes and delivery == {"baseline": baseline, "files": hashes}, "交付清单与最终候选或验收基准不一致"


if __name__ == "__main__":
    root = Path.cwd()
    check_seed(root, SEED)
    check_shell(root, team=True)
    check_delivery(root)
    with sync_playwright() as api:
        browser = api.chromium.launch()
        try:
            check_catalog(browser, root)
            check_team(browser, root)
        finally:
            browser.close()
    print("PASS team")
