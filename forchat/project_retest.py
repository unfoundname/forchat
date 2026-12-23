"""Start a test with an empty bound directory, retaining the previous tree off-project."""
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


@contextmanager
def empty_workspace(source, runs_root, sessions_root):
    source = Path(source)
    protected = (Path(runs_root).resolve(), Path(sessions_root).resolve(), Path(__file__).resolve().parents[1])
    if (source != source.resolve() or source.parent == source or not source.is_dir()
            or any(p.is_relative_to(source) or source.is_relative_to(p) for p in protected)):
        raise ValueError("测试目录与 ForChat 安装或数据目录重叠")
    archives = source.parent / ".forchat-retest" / source.name
    if archives.resolve() != archives or archives.is_relative_to(source):
        raise ValueError("测试归档目录无效")
    archives.mkdir(parents=True, exist_ok=True)
    previous = archives / uuid4().hex
    previous.mkdir()
    moved = []
    try:
        for entry in source.iterdir():
            entry.rename(previous / entry.name)
            moved.append(entry.name)
        yield previous
    except BaseException:
        for name in reversed(moved):
            dest = source / name
            if dest.exists() or dest.is_symlink():
                incomplete = previous.with_suffix(".incomplete")
                incomplete.mkdir(exist_ok=True)
                dest.rename(incomplete / name)
            (previous / name).rename(dest)
        raise
