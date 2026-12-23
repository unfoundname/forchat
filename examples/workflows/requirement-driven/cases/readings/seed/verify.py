"""Existing checks used by the implementation owner, coordinator and reviewer."""
import sys

if sys.argv[1:] == ["total"]:
    from total import total

    assert total([8, -2, 1]) == 7
    assert total([]) == 0
elif sys.argv[1:] == ["labels"]:
    from labels import labels

    assert labels(["b", "a", "b", "A"]) == ["b", "a", "A"]
    assert labels([]) == []
else:
    raise SystemExit("Use verify.py total or verify.py labels")
