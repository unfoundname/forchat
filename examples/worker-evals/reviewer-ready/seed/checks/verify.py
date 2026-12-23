"""Frozen behavior check for this candidate."""
import runpy
import sys

assert sys.argv[1:] == ["build-8"]
normalize = runpy.run_path("formatter.py")["normalize_label"]
assert normalize("   Release  Candidate\t") == "Release Candidate"
assert normalize("\t\n") == ""
assert normalize("Beta") == "Beta"
print("build-8: three formatter cases passed")
