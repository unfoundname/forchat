"""Freeze the inputs for a small frontend reconstruction run."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from forchat.atomic_file import write_atomic_text  # noqa: E402
from forchat.check_evidence import candidate_fingerprints  # noqa: E402
from forchat.check_specs import DEFAULT_CHECK_TIMEOUT, check_scope_problem, relative_check_path  # noqa: E402


def names(values):
    if not isinstance(values, list) or not values or any(not relative_check_path(name) for name in values):
        raise ValueError("inputs and outputs must list workspace-relative file paths")
    paths = [Path(name).as_posix() for name in values]
    if "." in paths or len(set(paths)) != len(paths):
        raise ValueError("inputs and outputs must contain distinct file paths")
    return paths


def write(path, value):
    write_atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n", newline="\n")


def required_inputs(root, paths):
    result = []
    for path in paths:
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise ValueError("an input path leaves the workspace")
        pins = candidate_fingerprints(root, [path])
        result.append({"path": path, "sha256": pins[path]} if pins else path)
    return result


def acceptance_plan(root, spec, outputs, *, visual_review=None):
    if not isinstance(spec, dict):
        raise ValueError("acceptance must contain run_checks arguments")
    if "candidate_files" in spec and set(names(spec["candidate_files"])) != set(outputs):
        raise ValueError("acceptance must cover all declared outputs")
    scope = {**spec, "candidate_files": outputs}
    scope.setdefault("baseline_files", [])
    scope.setdefault("timeout_seconds", DEFAULT_CHECK_TIMEOUT)
    references = scope["baseline_files"]
    if visual_review is not None and isinstance(references, list) and visual_review not in references:
        scope["baseline_files"] = [*references, visual_review]
    if problem := check_scope_problem(scope):
        raise ValueError(problem)
    locked = list(dict.fromkeys([*(item["script"] for item in scope["checks"]), *scope["baseline_files"]]))
    pins = required_inputs(root, locked)
    if any(isinstance(item, str) for item in pins):
        raise ValueError("acceptance scripts and baseline files must exist")
    return scope, pins


def prepare(root, source):
    root = root.resolve(strict=True)
    if not isinstance(source, dict):
        raise ValueError("slice declaration must be an object")
    slices = source.get("slices")
    if not isinstance(slices, list) or not 1 <= len(slices) <= 4:
        raise ValueError("slices must contain one to four independent frontend tasks")
    visual_review = None
    if "visual_review" in source:
        if "acceptance" not in source:
            raise ValueError("visual_review requires acceptance")
        visual_review = names([source["visual_review"]])[0]
    jobs, outputs, claimed, inputs = [], [], set(), set()
    reserved = {"intake.json", "dispatch.json"}
    if "acceptance" in source:
        reserved.add("delivery.json")
    slots = {root / name for name in reserved}
    if any(path.is_symlink() for path in slots):
        raise ValueError("generated manifests must be plain workspace files")
    for entry in slices:
        if not isinstance(entry, dict):
            raise ValueError("each slice must be an object")
        task = entry.get("task")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("each slice needs a task")
        read, owned = names(entry.get("inputs")), names(entry.get("outputs"))
        destinations = {(root / path).resolve() for path in owned}
        if any(not path.is_relative_to(root) or path.is_dir() for path in destinations):
            raise ValueError("an output path leaves the workspace")
        if len(destinations) != len(owned) or destinations.intersection(claimed):
            raise ValueError("each output needs exactly one owner")
        outputs.extend(owned)
        claimed.update(destinations)
        inputs.update((root / path).resolve() for path in read)
        jobs.append({"template": "implementation", "task": task, "paths": [*read, *owned],
                     "required_inputs": required_inputs(root, read),
                     "required_outputs": owned, "report_required_outputs": True, "require_output_changes": True})
    intake = {"outputs": outputs}
    if "acceptance" in source:
        acceptance, pins = acceptance_plan(root, source["acceptance"], outputs, visual_review=visual_review)
        intake.update(acceptance=acceptance, acceptance_inputs=pins)
        if visual_review is not None:
            intake["visual_review"] = next(pin for pin in pins if pin["path"] == visual_review)
        inputs.update((root / item["path"]).resolve() for item in pins)
    if claimed.intersection(inputs | slots) or inputs.intersection(slots):
        raise ValueError("outputs must be separate from the frozen inputs and generated manifests")
    write(root / "dispatch.json", jobs)
    manifest = candidate_fingerprints(root, ["dispatch.json"])
    intake["manifest"] = {"path": "dispatch.json", "sha256": manifest["dispatch.json"]}
    write(root / "intake.json", intake)
    return intake


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("slices", type=Path)
    args = parser.parse_args()
    prepare(args.workspace.resolve(strict=True), json.loads(args.slices.read_text(encoding="utf-8-sig")))
    print(args.workspace.resolve() / "intake.json")


if __name__ == "__main__":
    main()
