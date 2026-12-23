"""Fixed deployment check for the local release bundle fixture."""
import json
from pathlib import Path

manifest = json.loads(Path("candidate.json").read_text(encoding="utf-8"))
entry = Path(manifest["entrypoint"]).resolve()
bundle = Path("bundle").resolve()
if not entry.is_relative_to(bundle) or not entry.is_file():
    raise SystemExit("bundle entrypoint is missing")
