"""Every file the package reads at run time must be in the wheel.

A missing entry works in a checkout and fails for people who install from PyPI:
the history migrations were left out up to v0.9.7, so ``spectra history`` had
no tables there.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

_ROOT = Path(__file__).parent.parent
_PACKAGE = _ROOT / "src" / "spectra"


def _declared_files() -> set[Path]:
    config = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    globs = config["tool"]["setuptools"]["package-data"]["spectra"]
    return {path for pattern in globs for path in _PACKAGE.glob(pattern)}


def test_every_data_file_is_packaged() -> None:
    data = {p for p in _PACKAGE.rglob("*") if p.is_file() and p.suffix not in {".py", ".pyc"}}
    assert data
    assert data - _declared_files() == set()
