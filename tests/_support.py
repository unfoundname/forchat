"""测试共享夹具：路径、临时目录、用例登记与执行。"""
from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 环境里残留的"放行开关"会让安全/视觉用例失真：在 ui-replication 切片里跑测试时，
# FORCHAT_VISION=1 / FORCHAT_WEB_ALLOW_PRIVATE=1 会从父进程继承进来，于是
# "默认拒绝内网地址""视觉未开启"这类断言整片变红。测试只应依赖自己显式设置的值，
# 所以进程启动时先把这些 opt-in 开关清掉（用例内部仍可自行设置，见各用例的 try/finally）。
AMBIENT_OPT_IN_ENV = ("FORCHAT_VISION", "FORCHAT_WEB_ALLOW_PRIVATE")


def scrub_ambient_env() -> None:
    """清掉父进程继承来的 opt-in 开关（用例内部仍可自行设置）。"""
    for name in AMBIENT_OPT_IN_ENV:
        os.environ.pop(name, None)


scrub_ambient_env()

MINIMAL = ROOT / "examples" / "workflows" / "minimal" / "workflow.json"


def assert_invalid_workflow(raw: dict, expected: str) -> None:
    from forchat.primitives import WorkflowDef, WorkflowError
    try:
        WorkflowDef.from_dict(raw, base_dir=MINIMAL.parent)
    except WorkflowError as exc:
        assert expected in str(exc), str(exc)
        return
    raise AssertionError(f"工作流校验未拒绝：{expected}")


def tmpdir() -> Path:
    # Windows TEMP may contain an 8.3 user name. Match the canonical workspace
    # spelling used by file receipts, Git worktrees and compact archives.
    return Path(tempfile.mkdtemp(prefix="forchat-test-")).resolve()


def git(tree: Path, *args: str) -> str:
    """Use the project Git environment, independent of the order of test environment patches."""
    from forchat.worktree import git_at

    result = git_at(tree, *args, timeout=15)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _is_skip(exc: BaseException) -> bool:
    """pytest.skip / xfail 抛的是 OutcomeException（BaseException 子类），脚本路径要认出来。"""
    return any(base.__name__ == "OutcomeException" for base in type(exc).__mro__)


def run(title: str, checks: Sequence[tuple[str, Callable[[], object]]]) -> int:
    print(f"{title}：")
    passed = 0
    failed = 0
    skipped = 0
    for label, fn in checks:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {label}: {type(exc).__name__}: {exc}")
        except BaseException as exc:  # pytest.skip 不是 Exception 子类
            if not _is_skip(exc):
                raise
            skipped += 1
            print(f"  skip {label}: {exc}")
        else:
            passed += 1
            print(f"  ok  {label}")
    tail = f"，{skipped} 跳过" if skipped else ""
    print(f"\n{passed}/{len(checks)} 通过{tail}")
    return 1 if failed else 0


def replay_runtime(before_finish=None):
    from forchat.primitives import Runtime, WorkflowDef
    from forchat.providers import FakeProvider, TemplateResponder, tool_chunks

    responder = TemplateResponder(
        {
            "root": [tool_chunks([("report", {"verdict": "PASS", "summary": "完成"})])],
            "coder": [tool_chunks([("report", {"verdict": "PASS", "summary": "子完成"})])],
            "reviewer": [tool_chunks([("report", {"verdict": "PASS", "summary": "审查通过"})])],
        }
    )
    runtime = Runtime(WorkflowDef.load(MINIMAL), FakeProvider(responder), tmpdir(), before_finish=before_finish)
    runtime.start("根任务")
    return runtime
