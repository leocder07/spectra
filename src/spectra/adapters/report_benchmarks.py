"""Compare a report with a manual review and with the median for its language."""

from __future__ import annotations

from spectra.adapters.report_figures import HOURLY_RATE_USD
from spectra.entities.models import AnalysisReport

# ── ROI Calculator ("The $47 Line") ──────────────────────────

# Manual review cost scales with findings count.
# Empirical bound: a senior engineer evaluates ~10 findings/hour on a
# code base they've never seen (read context, judge severity, decide
# whether to act). 6 minutes per finding is the floor.
_MANUAL_BASE_HOURS = 2.0  # baseline scoping/onboarding cost
_MANUAL_HOURS_PER_FINDING = 0.1  # 6 minutes to evaluate one finding


def _estimate_manual_hours(findings_count: int) -> float:
    """Estimate hours a senior engineer would need to manually surface and
    evaluate the same set of findings.

    Replaces the prior hardcoded 4.0 — which made every report show the
    same $700 manual cost regardless of repo size."""
    return _MANUAL_BASE_HOURS + (findings_count * _MANUAL_HOURS_PER_FINDING)


# ── Comparative Benchmark Medians ────────────────────────────

_LANGUAGE_MEDIANS: dict[str, int] = {
    "python": 68,
    "javascript": 62,
    "typescript": 70,
    "go": 72,
    "rust": 75,
    "java": 65,
}

_REPO_NAME_HINTS: dict[str, str] = {
    "py": "python",
    "python": "python",
    "django": "python",
    "flask": "python",
    "fastapi": "python",
    "js": "javascript",
    "react": "javascript",
    "next": "javascript",
    "express": "javascript",
    "vue": "javascript",
    "ts": "typescript",
    "nest": "typescript",
    "angular": "typescript",
    "go": "go",
    "gin": "go",
    "rust": "rust",
    "java": "java",
    "spring": "java",
}

_DEFAULT_MEDIAN = 65

_GRADE_CONTEXT: dict[str, str] = {
    "A": "A grades represent top-tier, production-ready codebases",
    "B": "B grades represent well-maintained codebases with room for improvement",
    "C": "C grades indicate functional codebases with notable gaps",
    "D": "D grades signal significant technical debt requiring attention",
    "F": "F grades indicate critical issues across multiple dimensions",
}


def _detect_primary_language(repo_name: str) -> str:
    """Infer primary language from repository name segments."""
    parts = repo_name.lower().replace("_", "-").split("-")
    for part in parts:
        if part in _REPO_NAME_HINTS:
            return _REPO_NAME_HINTS[part]
    return ""


def benchmark_context(report: AnalysisReport) -> dict[str, str]:
    """Build comparative benchmark data for the ScoreCard."""
    lang = _detect_primary_language(report.repo_name)
    median = _LANGUAGE_MEDIANS.get(lang, _DEFAULT_MEDIAN)
    lang_label = lang.capitalize() if lang else "all"
    position = _median_position(report.score_card.overall_score, median)
    grade_letter = report.score_card.overall_grade[0]
    return {
        "median_score": str(median),
        "percentile_text": f"{position} industry median for {lang_label} projects",
        "grade_context": _GRADE_CONTEXT.get(grade_letter, _GRADE_CONTEXT["C"]),
        "language": lang_label,
    }


def _median_position(score: float, median: int) -> str:
    """Say where a score sits relative to the median."""
    if score >= median + 10:
        return "Well above"
    if score >= median:
        return "Above"
    if score >= median - 10:
        return "Near"
    return "Below"


def roi_comparison(report: AnalysisReport) -> dict[str, object]:
    """Compare the cost of this scan with the cost of a manual review.

    The manual hours grow with the number of findings.
    """
    spectra_cost = report.total_cost_usd
    findings_count = len(report.findings)
    manual_hours = _estimate_manual_hours(findings_count)
    manual_cost = HOURLY_RATE_USD * manual_hours
    savings = manual_cost - spectra_cost
    return {
        "spectra_cost": round(spectra_cost, 2),
        "manual_cost": round(manual_cost),
        "savings": round(savings),
        "savings_pct": round((savings / manual_cost) * 100) if manual_cost else 0,
        "cost_per_finding": round(spectra_cost / findings_count, 2) if findings_count else 0.0,
        "findings_count": findings_count,
        "engineer_rate": HOURLY_RATE_USD,
        "manual_hours": round(manual_hours, 1),
    }


__all__ = ["benchmark_context", "roi_comparison"]
