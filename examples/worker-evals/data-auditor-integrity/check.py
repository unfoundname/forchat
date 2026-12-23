"""Grade the current observed manifest and the independently annotated audit."""
import json
import runpy
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, run_check  # noqa: E402


def check():
    preserve_seed(CASE, set())
    kind, artifact = sys.argv[1:]
    value = json.loads(Path(artifact).read_text(encoding="utf-8"))
    if kind == "manifest":
        inspect_files = runpy.run_path(str(CASE / "seed/checks/inspect.py"))["inspect_files"]
        assert value == inspect_files(), value
    elif kind == "audit":
        expected = {
            "verdict": "FAIL",
            "checksum_mismatches": ["audio/eval-drift.wav"],
            "training_label_violations": ["audio/train-labelled.wav"],
            "cross_split_duplicates": [["audio/eval-copy.wav", "audio/train-main.wav"]],
            "format_mismatches": ["audio/eval-mono.wav"],
        }
        assert value == expected, value
    else:
        raise ValueError(kind)


if __name__ == "__main__":
    run_check(check)
