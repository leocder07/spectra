"""Create the files Spectra keeps between runs so that only their owner can read them.

SQLite creates a database with the process umask, which is usually readable
by everyone on the machine. Creating the file first closes that gap; SQLite
gives its ``-wal`` and ``-shm`` siblings the same mode.
"""

from __future__ import annotations

import os
import stat
from contextlib import suppress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_OWNER_ONLY = 0o600


def prepare_private_file(path: Path) -> None:
    """Make ``path`` an owner-only regular file, creating it when missing.

    A folder that already exists keeps its mode, because ``--memory-dir`` can
    name a shared one. One where every user may replace files is refused.

    Raises:
        OSError: when ``path`` is a link or anything but a regular file, or
            when any user can replace it.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _refuse_open_folder(path.parent)
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, _OWNER_ONLY))
    # A database from an older version can still have companions open to others.
    for suffix in ("", "-wal", "-shm"):
        with suppress(FileNotFoundError):
            _make_owner_only(path.with_name(path.name + suffix))


def _refuse_open_folder(folder: Path) -> None:
    """Refuse a folder where any user can swap a file for their own.

    The sticky bit, as on ``/tmp``, stops that. Write access for the group is
    allowed: many systems give each user a group of their own.
    """
    mode = folder.stat().st_mode
    if os.name == "posix" and mode & stat.S_IWOTH and not mode & stat.S_ISVTX:
        msg = f"every user can replace files in {folder}, so Spectra won't store data there: run chmod o-w on it"
        raise OSError(msg)


def _make_owner_only(path: Path) -> None:
    """Close an existing file to other users.

    Never open it: closing it again would drop the locks that SQLite holds on
    the same file elsewhere in this process.
    """
    found = os.lstat(path)
    if not stat.S_ISREG(found.st_mode):
        msg = f"{path} is a link or a special file, so Spectra won't store data in it"
        raise OSError(msg)
    if stat.S_IMODE(found.st_mode) & 0o077:
        with suppress(PermissionError, NotImplementedError):
            path.chmod(_OWNER_ONLY)


__all__ = ["prepare_private_file"]
