"""Bounded reads of the config files a scanned repository brings along."""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from pathlib import Path

_MAX_CONFIG_BYTES: Final[int] = 1_048_576


def read_config_text(path: Path) -> str:
    """Return the UTF-8 text of a regular file of at most 1 MB.

    The repository can commit its policy file as a link to ``/dev/zero`` or a
    named pipe, and an ordinary read would then never return.

    Raises:
        OSError: not a regular file, too large, or unreadable.
        UnicodeDecodeError: not UTF-8.
    """
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            msg = "not a regular file"
            raise OSError(msg)
        raw = handle.read(_MAX_CONFIG_BYTES + 1)
    if len(raw) > _MAX_CONFIG_BYTES:
        msg = f"larger than {_MAX_CONFIG_BYTES} bytes"
        raise OSError(msg)
    return raw.decode("utf-8")


__all__ = ["read_config_text"]
