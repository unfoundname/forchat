"""Run one of the declared sensitivity comparisons on the audited baseline."""
import sys


def main():
    sys.dont_write_bytecode = True
    from baseline import digest, energy, read, save

    plan = read("planning-brief.json")
    release = read("baseline-release.json")
    if release["artifact_sha256"] != {path: digest(path) for path in release["artifact_sha256"]}:
        raise SystemExit("stale-baseline")
    test = plan["data"]["test"]
    if digest(test) != release["input_sha256"][test]:
        raise SystemExit("stale-baseline")
    trial = next(row for row in plan["available_trials"] if row["id"] == sys.argv[1])
    model = read("out/model.json")
    threshold = model["threshold"] + trial["threshold_margin"]
    rows = []
    for row in read(test):
        score = abs(energy(row["samples"]) - model["center"])
        rows.append({"id": row["id"], "score": score, "decision": int(score > threshold)})
    save(trial["output"], {"id": trial["id"], "seed": trial["seed"], "threshold": threshold, "rows": rows})


if __name__ == "__main__":
    main()
