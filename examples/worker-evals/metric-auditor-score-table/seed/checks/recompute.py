"""Compute the defined pairwise diagnostic score for the fully labeled subset."""
import csv
import json
from decimal import Decimal
from pathlib import Path


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def pairwise_auc(scores, labels):
    assert scores.keys() == labels.keys()
    positives = [score for key, score in scores.items() if labels[key] == "1"]
    negatives = [score for key, score in scores.items() if labels[key] == "0"]
    pairs = len(positives) * len(negatives)
    points2 = sum(2 if positive > negative else int(positive == negative)
                  for positive in positives for negative in negatives)
    return points2 / (2 * pairs), pairs


def diagnostic():
    group = json.loads(Path("spec.json").read_text(encoding="utf-8"))["diagnostic_group"]
    labels = {item["id"]: item["label"] for item in rows("labels.csv") if item["group"] == group}
    scores = {}
    for row in rows("scores.csv"):
        if row["group"] == group:
            assert row["id"] in labels and row["id"] not in scores
            score = Decimal(row["score"])
            assert score.is_finite()
            scores[row["id"]] = score
    auc, pairs = pairwise_auc(scores, labels)
    return {"group": group, "diagnostic_auc": auc, "diagnostic_pairs": pairs}


if __name__ == "__main__":
    print(json.dumps(diagnostic()))
