"""Let one process at a time create the key that later runs will share."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import TYPE_CHECKING

from spectra.infrastructure.cache_adapter import default_cache_path

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def first_run_lock() -> Iterator[None]:
    """Hold a lock shared by this user's runs while the block runs.

    Without it, two first runs can each save a key and go on with different
    ones. Where no lock can be had (Windows, a read-only home), the block runs
    anyway: callers read the key again after saving it, which covers most cases.
    """
    handle = _open_locked()
    try:
        yield
    finally:
        if handle is not None:
            os.close(handle)  # also releases the lock


def _open_locked() -> int | None:
    try:
        import fcntl

        path = default_cache_path().with_name("first-run.lock")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except (ImportError, OSError):
        return None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
    except OSError:
        os.close(handle)
        return None
    return handle


__all__ = ["first_run_lock"]
