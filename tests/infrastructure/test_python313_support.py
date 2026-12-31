"""Regression tests for Python 3.13 support declarations (#101).

Spectra declares Python 3.13 support in the package classifiers. This test
fails if the declaration is dropped.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def test_python313_classifier_declared() -> None:
    """pyproject.toml advertises Python 3.13 support."""
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    classifiers = data["project"]["classifiers"]

    assert "Programming Language :: Python :: 3.13" in classifiers, "Python 3.13 classifier missing from pyproject.toml"
