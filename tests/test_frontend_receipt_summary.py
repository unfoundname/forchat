"""The model can read frontend totals before detailed rows are truncated."""
import json

from forchat.tools.verify_frontend_candidate import candidate_runner, verify_frontend_candidate


def test_counts_include_all_receipt_rows_before_details():
    checks = [{"id": "web-build", "passed": True}]
    checks.extend({"id": f"page-{i}", "passed": True, "screenshot": f"{i}.png"} for i in range(104))
    checks.append({"id": "broken-control", "passed": False, "screenshot": "failed.png"})
    receipt = {"checks": checks, "file": "artifacts/candidate-123456789abc-12345678/receipt.json",
               "passed": False, "commit": "a" * 40, "archive_sha256": "b" * 64, "plan_sha256": "c" * 64}
    token = candidate_runner.set(lambda: receipt)
    try:
        payload = verify_frontend_candidate()
    finally:
        candidate_runner.reset(token)
    assert payload.index('"check_counts"') < payload.index('"checks"')
    assert json.loads(payload)["check_counts"] == {"total": 106, "passed": 105, "failed": 1, "with_screenshot": 105}
