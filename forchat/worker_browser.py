"""Keep synchronous browser objects on their owning thread for one worker delivery."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar, copy_context

_WORKER: ContextVar[_Session | None] = ContextVar("worker_browser", default=None)
_ACTIVE: ContextVar[_Session | None] = ContextVar("browser_request", default=None)


class _Session:
    def __init__(self):
        self.pool = None
        self.resources = ExitStack()
        self.page = None
        self.entry = None
        self.rendered = {}
        self.errors = []
        self.private = set()
        self.listener = None
        self.interactive = False
        self.response = None

    def note_error(self, error):
        self.errors.append(error)
        if self.listener:
            self.listener(error)

    def reset(self):
        self.resources.close()
        self.page = self.entry = None
        self.rendered = {}
        self.errors = []
        self.private = set()
        self.listener = self.response = None

    def invoke(self, execute, raw):
        if self.pool is None:
            self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="forchat-page")
        return self.pool.submit(copy_context().run, execute, raw).result()

    def close(self):
        if self.pool:
            try:
                self.pool.submit(self.reset).result()
            finally:
                self.pool.shutdown()


@contextmanager
def worker_browser_scope():
    session = _Session()
    token = _WORKER.set(session)
    try:
        yield session
    finally:
        _WORKER.reset(token)
        session.close()


def invoke_browser(execute, raw, *, interactive=False):
    session = _WORKER.get()
    if session is None:
        with worker_browser_scope():
            return invoke_browser(execute, raw, interactive=interactive)
    session.interactive = interactive
    token = _ACTIVE.set(session)
    try:
        return session.invoke(execute, raw)
    finally:
        _ACTIVE.reset(token)


def active_browser():
    return _ACTIVE.get()
