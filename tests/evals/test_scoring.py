"""Matching and counting rules of the eval harness."""

from __future__ import annotations

import pytest

from evals.models import Label
from evals.scoring import matches
from spectra.entities.models import FileLocation, Finding

LABEL = Label(
    file="app/store.py",
    line_start=20,
    line_end=22,
    dimensions=("security", "quality"),
    severities=("high",),
    keywords=("injection",),
)


def _finding(**overrides) -> Finding:
    values = {"path": "app/store.py", "start": 20, "end": 22, "dimension": "security", "title": "SQL Injection"}
    values |= overrides
    return Finding(
        id="sec-000",
        dimension=values["dimension"],
        severity="high",
        title=values["title"],
        description="",
        location=FileLocation(file_path=values["path"], line_start=values["start"], line_end=values["end"]),
        recommendation="",
        agent_role="security",
        confidence=0.9,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"dimension": "quality"},
        {"path": "store.py"},
        {"start": 10, "end": 40},
        {"start": 17, "end": None},
        {"start": 25, "end": None},
    ],
)
def test_matches_the_labelled_defect(overrides):
    assert matches(LABEL, _finding(**overrides), "flawed")


@pytest.mark.parametrize(
    "overrides",
    [
        {"dimension": "performance"},
        {"path": "app/other.py"},
        {"path": "tore.py"},
        {"path": ""},
        {"title": "Missing docstring"},
        {"start": 16, "end": None},
        {"start": 26, "end": None},
    ],
)
def test_rejects_other_findings(overrides):
    assert not matches(LABEL, _finding(**overrides), "flawed")


def test_fixed_variant_ignores_line_numbers():
    assert matches(LABEL, _finding(start=90, end=91), "fixed")
