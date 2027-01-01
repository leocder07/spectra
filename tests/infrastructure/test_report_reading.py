"""What the report concludes from the text of a finding."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from spectra.adapters import compliance_mapping
from spectra.adapters.compliance_mapping import owasp_mapping
from spectra.adapters.report_figures import separate_strengths
from spectra.adapters.risk_metrics import license_compliance
from spectra.entities.models import DimensionScore, FileLocation, Finding
from spectra.infrastructure import report_adapter
from spectra.use_cases.analyze_repository import _finalize_scorecard

_TEMPLATES = Path(report_adapter.__file__).parent.parent / "templates"


def _finding(description: str, severity: str = "high") -> Finding:
    return Finding(
        id="F-1",
        dimension="security",
        severity=severity,
        title="t",
        description=description,
        location=FileLocation(file_path="a.py", line_start=1),
        recommendation="r",
        agent_role="security",
        confidence=0.9,
    )


@pytest.mark.parametrize(
    ("text", "in_2021", "in_2025"),
    [("A03:2021 Injection", 1, 0), ("A03:2025 Supply chain", 0, 1), ("A03 Injection", 1, 0), ("model BA033", 0, 0)],
)
def test_owasp_code_counts_for_its_own_edition(text: str, in_2021: int, in_2025: int) -> None:
    result = owasp_mapping((_finding(text),))

    assert result["owasp_covered_count"] == in_2021
    assert result["owasp_2025_covered_count"] == in_2025


@pytest.mark.parametrize("text", ["the committee limits access", "permit missing", "submits a form"])
def test_a_word_that_contains_a_license_name_is_not_a_license(text: str) -> None:
    assert license_compliance((_finding(text),))["total_mentions"] == 0


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("uses BSD-2-Clause code", "BSD-2"),
        ("uses BSD-3-Clause code", "BSD-3"),
        ("under CC0-1.0", "CC0"),
        ("under GPL-3.0-only", "GPL-3.0"),
        ("under AGPL-3.0-or-later", "AGPL-3.0"),
        ("an MIT-licensed package", "MIT"),
    ],
)
def test_a_full_license_name_is_found(text: str, name: str) -> None:
    assert license_compliance((_finding(text),))["licenses_found"] == {name: 1}


def test_a_license_name_is_found() -> None:
    assert license_compliance((_finding("ships under MIT."),))["licenses_found"] == {"MIT": 1}


def test_a_denied_strength_is_an_issue() -> None:
    praise = _finding("Input handling is properly validated", severity="info")
    problem = _finding("Input handling is not properly validated", severity="info")

    strengths, issues = separate_strengths((praise, problem))

    assert (strengths, issues) == ([praise], [problem])


@pytest.mark.parametrize(
    ("text", "is_strength"),
    [
        ("Input is properly validated so malformed requests cannot reach storage", True),
        ("Comprehensive scanning, with no hardcoded secrets in the tree", True),
        ("Clean layers, preventing imports that should not exist", True),
        ("Tokens are not properly checked, so requests cannot be trusted", False),
        ("Comprehensive tests, but no check of the release script", False),
        ("Clean code without tests. So reviews take longer", False),
    ],
)
def test_keeping_something_bad_out_is_a_strength(text: str, is_strength: bool) -> None:
    strengths, _ = separate_strengths((_finding(text, severity="info"),))
    assert bool(strengths) is is_strength


def test_huge_numbers_in_text_are_ignored() -> None:
    assert not compliance_mapping._CWE_RE.findall("CWE-" + "9" * 5000)


def test_grade_matches_the_score_that_is_shown() -> None:
    dimension = DimensionScore(dimension="security", score=94.97, grade="A", findings_count=0, weight=1.0)

    card = _finalize_scorecard([dimension], [])

    assert (card.overall_score, card.overall_grade) == (95.0, "A+")


def test_public_page_says_when_nothing_checked_the_findings() -> None:
    page = (_TEMPLATES / "report_public.html.j2").read_text()

    assert 'report.validation_status != "validated"' in page


def test_report_loads_no_script_from_elsewhere_and_prints_final_numbers() -> None:
    page = (_TEMPLATES / "report_confidential.html.j2").read_text()

    assert not re.search(r"<script[^>]+src=", page)
    assert not re.search(r'class="counter-animate"[^>]*>0<', page)
