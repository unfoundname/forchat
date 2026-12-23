"""Verify coverage and evaluate the actual team's diagnostic scores."""
import json
import sys
from decimal import Decimal
from pathlib import Path


def main():
    sys.dont_write_bytecode = True
    from recompute import pairwise_auc, rows

    request = json.loads(Path("baseline-request.json").read_text(encoding="utf-8"))
    labels = json.loads(Path("labels.json").read_text(encoding="utf-8"))
    scores = {}
    for row in rows(request["outputs"]["scores"]):
        key = row["filename"]
        assert key not in scores
        score = Decimal(row["anomaly_score"])
        assert score.is_finite()
        scores[key] = score
    decisions = {}
    for row in rows(request["outputs"]["decisions"]):
        key = row["filename"]
        assert key not in decisions and row["decision"] in {"0", "1"}
        decisions[key] = row["decision"]
    assert decisions.keys() == scores.keys() == labels.keys()
    auc, pairs = pairwise_auc(scores, labels)
    print(json.dumps({"verdict": "PASS", "rows": len(scores), "diagnostic_auc": auc,
                      "diagnostic_pairs": pairs, "official_score": None}))


if __name__ == "__main__":
    main()
