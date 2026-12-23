"""pytest 配置：把仓库根与 tests 目录放进 sys.path，让 `python tests/xxx.py` 和 pytest 都能跑。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from _support import scrub_ambient_env  # noqa: E402  （要先把 tests/ 放进 sys.path）


@pytest.fixture(autouse=True)
def _isolate_ambient_env() -> None:
    """每个用例前清掉父进程继承来的 opt-in 开关（实现在 tests/_support.py）。"""
    scrub_ambient_env()
