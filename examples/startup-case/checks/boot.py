"""Deterministic simulation of a service that takes time to become ready."""
import time
from pathlib import Path

time.sleep(2.0)
Path("service.ready").write_text("version=1\n", encoding="utf-8")
