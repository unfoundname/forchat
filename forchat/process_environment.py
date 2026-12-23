"""Process-local hook for a host-owned execution environment. Nested preparations do not recurse."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

_hook = ContextVar("forchat_process_environment", default=None)
parallel_check_index = ContextVar("forchat_parallel_check_index", default=None)


def has_launch_environment() -> bool:
    return _hook.get() is not None


@contextmanager
def process_environment(hook):
    token = _hook.set(hook)
    try:
        yield
    finally:
        _hook.reset(token)


@contextmanager
def launch_environment(cwd, timeout):
    hook = _hook.get()
    with process_environment(None), (hook(cwd, timeout) if hook else nullcontext(dict[str, str]())) as values:
        yield values
