"""The figures the HTML report shows: severities, grades, hours and coverage."""

from __future__ import annotations

import re

from spectra.adapters.brand import build_verdict, dim_label
from spectra.entities.enums import AgentRole, Dimension, Grade
from spectra.entities.models import AnalysisReport, DimensionScore, Finding

DIMENSIONS_ORDER: tuple[Dimension, ...] = (
    "architecture",
    "security",
    "quality",
    "documentation",
    "maintainability",
    "performance",
)

_GRADE_CLASS: dict[str, str] = {
    "A+": "grade-a",
    "A": "grade-a",
    "A-": "grade-a",
    "B+": "grade-b",
    "B": "grade-b",
    "B-": "grade-b",
    "C+": "grade-c",
    "C": "grade-c",
    "C-": "grade-c",
    "D+": "grade-d",
    "D": "grade-d",
    "D-": "grade-d",
    "F": "grade-f",
}

_BAR_CLASS: dict[str, str] = {
    "A+": "bar-a",
    "A": "bar-a",
    "A-": "bar-a",
    "B+": "bar-b",
    "B": "bar-b",
    "B-": "bar-b",
    "C+": "bar-c",
    "C": "bar-c",
    "C-": "bar-c",
    "D+": "bar-d",
    "D": "bar-d",
    "D-": "bar-d",
    "F": "bar-f",
}

_SEVERITY_ORDER: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
}

_STRENGTH_KEYWORDS: tuple[str, ...] = (
    "well-structured",
    "positive signal",
    "well-organized",
    "properly",
    "comprehensive",
    "good separation",
    "well-designed",
    "well-documented",
    "follows best",
    "clean",
)

# "Logging is not properly configured" is a problem, not a strength.
_NEGATION_RE = re.compile(
    r"\b(?:not|no|never|without|missing|lacks?|lacking|cannot|should|could|however|but|except|improve)\b|n't\b"
)
# "so bad requests cannot pass" and "no hardcoded secrets" say that something bad is
# kept out. These parts are left out before the search for a negation.
_KEPT_OUT_RE = re.compile(
    r"\b(?:so|thus|therefore|ensuring|which means|preventing|prevents?)\b[^.;]*"
    r"|\b(?:no|without|never)\s+(?:\w+\s+){0,3}?(?:secrets?|credentials|vulnerabilit(?:y|ies)|injections?|leaks?|duplication)\b"
)

_SPECTRUM_COLOR: dict[str, str] = {
    "grade-a": "#22C55E",
    "grade-b": "#06B6D4",
    "grade-c": "#F59E0B",
    "grade-d": "#EF4444",
    "grade-f": "#EF4444",
}


def grade_class(grade: Grade) -> str:
    return _GRADE_CLASS.get(grade, "grade-f")


def bar_class(grade: Grade) -> str:
    return _BAR_CLASS.get(grade, "bar-f")


def critical_count(findings: tuple[Finding, ...]) -> int:
    return sum(1 for f in findings if f.severity == "critical")


def sort_by_severity(findings: list[Finding]) -> list[Finding]:
    """Sort findings: critical -> high -> medium -> low -> info."""
    return sorted(
        findings,
        key=lambda f: _SEVERITY_ORDER.get(f.severity, 5),
    )


def severity_distribution(
    findings: tuple[Finding, ...],
) -> dict[str, int]:
    """Count findings per severity level."""
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        if f.severity in counts:
            counts[f.severity] += 1
    return counts


def spectrum_segments(report: AnalysisReport) -> list[dict[str, object]]:
    """Build ordered spectrum bar segments from dimension scores."""
    return [
        {
            "label": dim_label(ds.dimension),
            "score": round(ds.score),
            "grade": ds.grade,
            "weight_pct": ds.weight * 100,
            "color": _SPECTRUM_COLOR.get(grade_class(ds.grade), "#EF4444"),
        }
        for ds in ordered_dimensions(report)
    ]


def ordered_dimensions(report: AnalysisReport) -> list[DimensionScore]:
    """List the scored dimensions in the order the report shows them."""
    scores = {d.dimension: d for d in report.score_card.dimensions}
    return [scores[dim] for dim in DIMENSIONS_ORDER if dim in scores]


def top_findings(findings: tuple[Finding, ...]) -> list[Finding]:
    """Return the top 5 actionable findings by severity."""
    sorted_all = sorted(
        findings,
        key=lambda f: _SEVERITY_ORDER.get(f.severity, 5),
    )
    return sorted_all[:5]


def _total_hours(findings: tuple[Finding, ...]) -> float:
    """Sum estimated_hours across all findings."""
    return round(sum(f.estimated_hours for f in findings), 1)


def _dimension_hours(
    findings: tuple[Finding, ...],
) -> dict[Dimension, float]:
    """Sum estimated hours per dimension."""
    hours: dict[Dimension, float] = {}
    for f in findings:
        hours[f.dimension] = hours.get(f.dimension, 0.0) + f.estimated_hours
    return {k: round(v, 1) for k, v in hours.items()}


def executive_summary(report: AnalysisReport) -> dict[str, object]:
    """Compute executive summary data for the HTML template."""
    dims = sorted(
        report.score_card.dimensions,
        key=lambda d: d.score,
        reverse=True,
    )
    bottom = dims[-3:] if len(dims) >= 3 else dims
    return {
        "verdict": build_verdict(report),
        "strengths": dims[:3],
        "concerns": list(reversed(bottom)),
        "critical_count": critical_count(report.findings),
        "total_findings": len(report.findings),
        "agents_count": len(report.agents_used),
        "duration": report.analysis_duration_seconds,
        "severity_dist": severity_distribution(report.findings),
        "total_tech_debt_hours": _total_hours(report.findings),
        "dimension_hours": _dimension_hours(report.findings),
    }


HOURLY_RATE_USD = 175  # Senior engineer market rate (unified)


# ── Existing Tech Debt / Compliance Functions ────────────────


def separate_strengths(
    findings: tuple[Finding, ...],
) -> tuple[list[Finding], list[Finding]]:
    """Split findings into strengths and actual issues.

    Returns:
        A tuple of (strengths, issues) where strengths are info-severity
        findings with positive language, and issues are everything else.
    """
    strengths: list[Finding] = []
    issues: list[Finding] = []
    for f in findings:
        text = f"{f.title} {f.description}".lower()
        is_positive = f.severity == "info" and any(kw in text for kw in _STRENGTH_KEYWORDS)
        if is_positive and not _NEGATION_RE.search(_KEPT_OUT_RE.sub("", text)):
            strengths.append(f)
        else:
            issues.append(f)
    return strengths, issues


def tech_debt_summary(
    findings: tuple[Finding, ...],
) -> dict[str, object]:
    """Aggregate tech debt data for the report template."""
    total_hours = sum(f.estimated_hours for f in findings)
    by_dimension: dict[str, float] = {}
    by_severity: dict[str, float] = {}
    for f in findings:
        by_dimension[f.dimension] = by_dimension.get(f.dimension, 0.0) + f.estimated_hours
        by_severity[f.severity] = by_severity.get(f.severity, 0.0) + f.estimated_hours
    return {
        "total_hours": round(total_hours, 1),
        "cost_usd": round(total_hours * HOURLY_RATE_USD),
        "hourly_rate": HOURLY_RATE_USD,
        "by_dimension": by_dimension,
        "by_severity": by_severity,
    }


# ── Analysis Coverage Summary ────────────────────────────────

_AGENT_ROLE_LABEL: dict[AgentRole, str] = {
    "meta_prompter": "MetaPrompter",
    "architecture": "Architecture",
    "security": "Security",
    "quality": "Quality",
    "documentation": "Documentation",
    "dependency": "Dependency",
    "performance": "Performance",
    "critique": "Critique",
}


def _format_token_count(total_tokens: int) -> str:
    """Format a token count as a compact string (e.g. '324K')."""
    if total_tokens >= 1_000_000:
        return f"{total_tokens / 1_000_000:.1f}M"
    if total_tokens >= 1_000:
        return f"{total_tokens / 1_000:.0f}K"
    return str(total_tokens)


def _format_duration(seconds: float) -> str:
    """Format analysis duration as a human-readable string."""
    if seconds >= 60:
        mins = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{mins}m {secs}s"
    return f"{seconds:.1f}s"


def coverage_summary(
    report: AnalysisReport,
) -> dict[str, object]:
    """Build transparency data for the Analysis Coverage section."""
    agent_names = [_AGENT_ROLE_LABEL.get(r, r) for r in report.agents_used]
    degraded_names = [dim_label(d) for d in report.degraded_dimensions]
    return {
        "agents_used": agent_names,
        "agents_count": len(report.agents_used),
        "hallucinations_removed": report.hallucination_removed_count,
        "is_degraded": report.is_degraded,
        "degraded_dimensions": degraded_names,
        "total_tokens": _format_token_count(report.total_tokens_used),
        "total_cost": f"${report.total_cost_usd:.2f}",
        "duration": _format_duration(report.analysis_duration_seconds),
    }


__all__ = [
    "DIMENSIONS_ORDER",
    "HOURLY_RATE_USD",
    "bar_class",
    "coverage_summary",
    "critical_count",
    "executive_summary",
    "grade_class",
    "ordered_dimensions",
    "separate_strengths",
    "severity_distribution",
    "sort_by_severity",
    "spectrum_segments",
    "tech_debt_summary",
    "top_findings",
]
