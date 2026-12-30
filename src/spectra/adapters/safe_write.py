"""Write an output file without following a link the scanned repo planted.

Reports land in the current folder by default. When that folder is an
untrusted checkout, it can hold ``spectra-report.html`` as a symlink to a
file of the user's, and a plain write would overwrite that file.
"""

from __future__ import annotations

from pathlib import Path


def _has_linked_folder(target: Path) -> bool:
    """True when a folder below the current one, on the way to ``target``, is a link.

    Folders above the current one belong to the user, not to a checkout.
    """
    here = Path.cwd()
    try:
        parts = (here / target).relative_to(here).parts[:-1]
    except ValueError:
        return False
    return any((here / Path(*parts[: depth + 1])).is_symlink() for depth in range(len(parts)))


def write_output(path: Path | str, text: str) -> None:
    """Write ``text`` to ``path``, replacing a symlink instead of following it.

    Raises:
        OSError: When a folder in the path is a symlink inside the current one.
    """
    target = Path(path)
    if _has_linked_folder(target):
        msg = f"output folder is a symlink: {target.parent}"
        raise OSError(msg)
    # /dev/stdout is a symlink too, and writing through it is the point.
    if target.is_symlink() and target.parent != Path("/dev"):
        target.unlink()
    target.write_text(text, encoding="utf-8")


__all__ = ["write_output"]
