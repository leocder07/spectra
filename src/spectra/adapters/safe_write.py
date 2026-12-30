"""Write an output file without following a link the scanned repo planted.

Reports land in the current folder by default. When that folder is an
untrusted checkout, it can hold ``spectra-report.html`` as a symlink to a
file of the user's, and a plain write would overwrite that file.
"""

from __future__ import annotations

from pathlib import Path


def write_output(path: Path | str, text: str) -> None:
    """Write ``text`` to ``path``, replacing a symlink instead of following it."""
    target = Path(path)
    # /dev/stdout is a symlink too, and writing through it is the point.
    if target.is_symlink() and target.parent != Path("/dev"):
        target.unlink()
    target.write_text(text, encoding="utf-8")


__all__ = ["write_output"]
