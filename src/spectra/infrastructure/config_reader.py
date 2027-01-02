"""Bounded reads of the config files a scanned repository brings along."""

from __future__ import annotations

import os
import stat
from collections import Counter
from typing import TYPE_CHECKING, Final

import yaml

if TYPE_CHECKING:
    from pathlib import Path

_MAX_CONFIG_BYTES: Final[int] = 1_048_576


def read_config_text(path: Path, *, follow_link: bool = True, errors: str = "strict") -> str:
    """Return the UTF-8 text of a regular file of at most 1 MB.

    The repository can commit its policy file as a link to ``/dev/zero`` or a
    named pipe, and an ordinary read would then never return. The checks run
    on the open file, so swapping it after a check changes nothing.

    Args:
        path: File to read.
        follow_link: Pass False for files the repository controls and that may
            not be links.
        errors: What to do with bytes that are not UTF-8, as in ``bytes.decode``.

    Raises:
        OSError: not a regular file, too large, or unreadable.
        UnicodeDecodeError: not UTF-8.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if not follow_link:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    return _read_open_file(os.open(path, flags), _MAX_CONFIG_BYTES).decode("utf-8", errors)


def read_repo_text(root: Path, relative: Path) -> str:
    """Return the text of a file under ``root``, following no link on the way.

    Raises:
        OSError: a link, not a regular file, too large, or unreadable.
        UnicodeDecodeError: not UTF-8.
    """
    return read_repo_bytes(root, relative, _MAX_CONFIG_BYTES).decode("utf-8")


def read_repo_bytes(root: Path, relative: Path, limit: int) -> bytes:
    """Return the content of a file under ``root``, following no link on the way.

    Each folder is opened from the one before it. A folder that is swapped for
    a link after the path was checked therefore can't lead out of ``root``.

    Raises:
        OSError: a link, not a regular file, over ``limit`` bytes, or unreadable.
    """
    if os.open not in os.supports_dir_fd:  # Windows
        return _read_open_file(os.open(root / relative, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), limit)
    folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in relative.parts[:-1]:
            inner = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = inner
        fd = os.open(relative.name or ".", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
    finally:
        os.close(folder)
    return _read_open_file(fd, limit)


def _read_open_file(fd: int, limit: int) -> bytes:
    """Check and read the open file, then close it."""
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            msg = "not a regular file"
            raise OSError(msg)
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        msg = f"larger than {limit} bytes"
        raise OSError(msg)
    return raw


def _refuse_repeated_keys(node: yaml.Node | None, seen: set[int]) -> None:
    """Walk the document; ``seen`` keeps an alias from being walked again."""
    if node is None or id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, yaml.SequenceNode):
        for item in node.value:
            _refuse_repeated_keys(item, seen)
    if isinstance(node, yaml.MappingNode):
        names = Counter(key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode))
        repeated = [name for name, count in names.items() if count > 1]
        if repeated:
            msg = f"key {repeated[0]!r} is given twice, line {node.start_mark.line + 1} on"
            raise yaml.YAMLError(msg)
        for _, value in node.value:
            _refuse_repeated_keys(value, seen)


def parse_config_yaml(text: str) -> object:
    """Parse YAML, refusing a repeated key.

    YAML parsers keep the last value, so a second ``severity_gate`` further
    down would silently turn off the first.

    Raises:
        yaml.YAMLError: invalid YAML or a repeated key.
    """
    _refuse_repeated_keys(yaml.compose(text, Loader=yaml.SafeLoader), set())
    return yaml.safe_load(text)


__all__ = ["parse_config_yaml", "read_config_text", "read_repo_bytes", "read_repo_text"]
