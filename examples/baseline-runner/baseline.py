"""A deterministic, standard-library baseline for the synthetic local case."""
import csv
import hashlib
import json
import platform
import sys
from pathlib import Path


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def energy(samples):
    return sum(abs(sample) for sample in samples)


def check_audit(request):
    path = request["audit"]
    if not Path(path).is_file():
        raise SystemExit(f"missing data audit: {path}")
    audit = read(path)
    if audit != {"verdict": "PASS", "inputs": {p: digest(p) for p in request["data"].values()}}:
        raise SystemExit("data audit is not bound to the actual inputs")
    return audit


def train(request, audit):
    data = read(request["data"]["train"])
    features = [energy(row["samples"]) for row in data]
    center = sum(features) / len(features)
    model = {"center": center, "threshold": max(abs(item - center) for item in features),
             "baseline_version": request["baseline_version"], "dataset_seed": request["dataset_seed"],
             "training_sha256": audit["inputs"][request["data"]["train"]]}
    save(request["outputs"]["model"], model)
    print(json.dumps({"phase": "train", "samples": len(features), **model}, sort_keys=True))


def save_table(path, header, rows):
    with Path(path).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def score(request, audit):
    outputs = request["outputs"]
    model = read(outputs["model"])
    if model["training_sha256"] != audit["inputs"][request["data"]["train"]]:
        raise SystemExit("the trained model is for different inputs")
    data = read(request["data"]["test"])
    rows = [(row["id"], abs(energy(row["samples"]) - model["center"])) for row in data]
    save_table(outputs["scores"], ["filename", "anomaly_score"],
               [(name, f"{value:.1f}") for name, value in rows])
    save_table(outputs["decisions"], ["filename", "decision"],
               [(name, int(value > model["threshold"])) for name, value in rows])
    evidence = {"baseline_version": request["baseline_version"], "dataset_seed": request["dataset_seed"],
                "environment": {"python": platform.python_version(), "device": "CPU", "dependencies": []},
                "audit": {"path": request["audit"], "sha256": digest(request["audit"])},
                "input_sha256": audit["inputs"], "commands": request["commands"],
                "output_sha256": {path: digest(path) for key, path in outputs.items() if key != "handoff"}}
    save(outputs["handoff"], evidence)
    print(json.dumps({"phase": "score", "samples": len(rows), "files": list(outputs.values())}, sort_keys=True))


if __name__ == "__main__":
    phase, path = sys.argv[1:]
    request = read(path)
    audit = check_audit(request)
    {"train": train, "score": score}[phase](request, audit)
