"""Create the files Spectra keeps between runs so that only their owner can read them.

SQLite creates a database with the process umask, which is usually readable
by everyone on the machine. Creating the file first closes that gap; SQLite
gives its ``-wal`` and ``-shm`` siblings the same mode.
"""

from __future__ import annotations

import os
import stat
from contextlib import suppress
from pathlib import Path

_OWNER_ONLY = 0o600


def prepare_private_file(path: Path) -> None:
    """Make ``path`` an owner-only regular file, creating it when missing.

    A folder that already exists keeps its mode, because ``--memory-dir`` can
    name a shared one.

    Raises:
        OSError: when ``path`` is a link or anything but a regular file.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, _OWNER_ONLY))
    # Never open an existing file here: closing it would drop the locks that
    # SQLite holds on the same file elsewhere in this process.
    found = os.lstat(path)
    if not stat.S_ISREG(found.st_mode):
        msg = f"{path} is a link or a special file, so Spectra won't store data in it"
        raise OSError(msg)
    if stat.S_IMODE(found.st_mode) & 0o077:
        with suppress(PermissionError, NotImplementedError):
            Path(path).chmod(_OWNER_ONLY)


__all__ = ["prepare_private_file"]
