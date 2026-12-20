"""Serialize sync and daily across processes. Daily calls sync in the same context."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
import sqlite3

_active = ContextVar("operation_dir", default=None)


class Busy(Exception):
    pass


@contextmanager
def exclusive(paths, dry_run=False):
    directory = paths.data_dir
    if dry_run or _active.get() == directory:
        yield
        return
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "operation.lock", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            raise Busy from None
        token = _active.set(directory)
        try:
            yield
        finally:
            _active.reset(token)
