import json

from .service import checked_snapshot


def overview():
    return json.dumps(checked_snapshot())
