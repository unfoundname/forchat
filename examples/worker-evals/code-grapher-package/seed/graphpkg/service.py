from . import core
from .missing import release_marker


def checked_snapshot():
    return core.snapshot(), release_marker()
