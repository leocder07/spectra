"""Reads dependency files from the workspace (Layer 4).

Separate from ``GitAdapter.read_file`` because lockfiles of ordinary
projects exceed its 1 MB cap. The symlink and traversal checks are the same,
and size and file type are checked on the open file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from spectra.infrastructure.config_reader import read_repo_text
from spectra.infrastructure.git_adapter import _reject_symlinks_in_path

_MAX_BYTES: Final[int] = 20 * 1024 * 1024


class LockfileReader:
    """Callable reader bound to one repository root."""

    def __init__(self, repo_dir: str) -> None:
        """Bind to ``repo_dir``; nothing outside it can be read."""
        self._root = Path(repo_dir).resolve()

    def __call__(self, file_path: str) -> str:
        """Return the text of ``file_path``.

        Raises:
            ValueError: symlink, path outside the root, or not UTF-8.
            OSError: not a regular file, too large, or unreadable.
        """
        target = self._root / file_path
        _reject_symlinks_in_path(target, self._root, file_path)
        if not target.resolve().is_relative_to(self._root):
            msg = "path is outside the repository"
            raise ValueError(msg)
        text = read_repo_text(self._root, target.relative_to(self._root), _MAX_BYTES)
        return text.removeprefix("\ufeff")


__all__ = ["LockfileReader"]
