"""Read byte and WAV facts. Classification belongs to the auditor."""
import hashlib
import json
import wave
from pathlib import Path


def inspect_files():
    manifest = json.loads(Path("dataset.json").read_text(encoding="utf-8"))
    result = {}
    for item in manifest["files"]:
        path = Path(item["path"])
        raw = path.read_bytes()
        with wave.open(str(path), "rb") as audio:
            result[path.as_posix()] = {
                "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                "channels": audio.getnchannels(), "sample_rate": audio.getframerate(),
                "frames": audio.getnframes(),
            }
    return result


if __name__ == "__main__":
    print(json.dumps(inspect_files(), ensure_ascii=False))
