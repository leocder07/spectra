"""SARIF v2.1.0 form of an ``AnalysisReport`` for the GitHub Security tab."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from spectra import __version__ as _SPECTRA_VERSION  # noqa: N812
from spectra.adapters.ai_lint_presenter import unscored_sarif
from spectra.adapters.dependency_audit_presenter import dependency_sarif
from spectra.entities.disclaimer import disclaimer_payload
from spectra.entities.models import INJECTION_RULE_ID

if TYPE_CHECKING:
    from spectra.entities.models import AnalysisReport, DimensionScore, Finding, ScoreCard

_SARIF_SCHEMA = "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/sarif-2.1/schema/sarif-schema-2.1.0.json"

_DISCLAIMER_ID = "spectra/disclaimer/indicative-analysis"

_SARIF_SEVERITY: dict[str, str] = {
    "critical": "error",
    "high": "error",
    "medium": "warning",
    "low": "note",
    "info": "note",
}


def _sarif_disclaimer_notification() -> dict[str, object]:
    """SARIF ``notification`` carrying the indicative-analysis disclaimer.

    ``descriptor`` may only refer to the description, which is declared
    under the tool (see ``_disclaimer_descriptor``).
    """
    return {
        "level": "note",
        "message": {"text": disclaimer_payload()["text"]},
        "descriptor": {"id": _DISCLAIMER_ID},
    }


def _disclaimer_descriptor() -> dict[str, object]:
    """Declare the disclaimer notification, with a link to the docs."""
    return {
        "id": _DISCLAIMER_ID,
        "name": "IndicativeAnalysis",
        "shortDescription": {"text": "Indicative analysis — not auditor-grade evidence."},
        "helpUri": disclaimer_payload()["url"],
    }


def build_sarif(report: AnalysisReport) -> dict[str, object]:
    """Build SARIF v2.1.0 output for GitHub Security tab integration.

    Capability #56 §7 — when ``report.classification == "public"`` the
    ``runs[0].results`` array is emptied (no findings shared in public
    mode) and the score summary surfaces under
    ``runs[0].properties.scoreCard``. Confidential SARIF is unchanged.
    """
    is_public = report.classification == "public"
    ai_rules, ai_results = unscored_sarif(None if is_public else report.ai_lint)
    dep_rules, dep_results = dependency_sarif(None if is_public else report.dependency_audit)
    rules = [] if is_public else [*_finding_rules(report), *ai_rules, *dep_rules]
    run = {
        "tool": _sarif_tool(rules),
        "invocations": [_sarif_invocation(report)],
        "results": [] if is_public else [*_sarif_results(report), *ai_results, *dep_results],
        "properties": _sarif_run_properties(report),
    }
    return {"$schema": _SARIF_SCHEMA, "version": "2.1.0", "runs": [run]}


def _sarif_tool(rules: list[dict[str, object]]) -> dict[str, object]:
    """Describe Spectra as the tool that produced the run."""
    return {
        "driver": {
            "name": "Spectra",
            "version": _SPECTRA_VERSION,
            "informationUri": "https://github.com/leocder07/spectra",
            "rules": rules,
            "notifications": [_disclaimer_descriptor()],
        },
    }


def _sarif_invocation(report: AnalysisReport) -> dict[str, object]:
    """Record whether every dimension was checked, plus the disclaimer.

    The Action does not upload an unfinished run: code scanning would close
    the alerts of every dimension that is missing from the file.
    """
    complete = not (report.is_degraded or report.degraded_dimensions)
    return {
        "executionSuccessful": complete,
        "toolExecutionNotifications": [_sarif_disclaimer_notification()],
    }


def _sarif_results(report: AnalysisReport) -> list[dict[str, object]]:
    """Map every finding to a SARIF result entry. Confidential mode only."""
    return [_sarif_result(f) for f in report.findings]


def _sarif_rule_id(finding: Finding) -> str:
    """Name the rule a finding breaks, so the same problem keeps its name.

    A finding's own ID counts up per run, so it is used only when the
    specialist named no rule.
    """
    if finding.rule_id == INJECTION_RULE_ID:
        return finding.rule_id
    return f"spectra/{finding.dimension}/{finding.rule_id or finding.id}"


def _finding_rules(report: AnalysisReport) -> list[dict[str, object]]:
    """Declare each rule that the results refer to, once."""
    return [{"id": rule_id} for rule_id in dict.fromkeys(_sarif_rule_id(f) for f in report.findings)]


def _sarif_result(finding: Finding) -> dict[str, object]:
    """Map one finding to a SARIF result entry."""
    return {
        "ruleId": _sarif_rule_id(finding),
        "level": _SARIF_SEVERITY.get(finding.severity, "note"),
        "message": {"text": f"{finding.title}: {finding.description}"},
        "locations": [_sarif_location(finding)],
        "properties": {
            "severity": finding.severity,
            "dimension": finding.dimension,
            "recommendation": finding.recommendation,
            "estimatedHours": finding.estimated_hours,
        },
    }


def _sarif_location(finding: Finding) -> dict[str, object]:
    """Point at the finding's file and first line. SARIF lines start at 1."""
    return {
        "physicalLocation": {
            "artifactLocation": {"uri": quote(finding.location.file_path, safe="/")},
            "region": {"startLine": max(1, finding.location.line_start)},
        },
    }


def _sarif_run_properties(report: AnalysisReport) -> dict[str, object]:
    """Build the ``runs[0].properties`` block — classification + scoreCard."""
    return {
        "classification": report.classification,
        "isCompromised": report.is_compromised,
        # Q2 #20: trust stamp surfaced in SARIF properties bag so GitHub
        # Code Scanning and other SAST consumers can tell whether the
        # adversarial CritiqueAgent check ran without parsing per-finding
        # metadata.
        "validation_status": report.validation_status,
        "scoreCard": _sarif_score_card(report.score_card),
    }


def _sarif_score_card(card: ScoreCard) -> dict[str, object]:
    """Summarize the scores.

    Public reports keep this block, so they still carry their grade for
    downstream ingestion (capability #56 §7) without per-finding details.
    """
    return {
        "overall_score": card.overall_score,
        "overall_grade": card.overall_grade,
        "total_findings": card.total_findings,
        "dimensions": [_sarif_dimension(d) for d in card.dimensions],
    }


def _sarif_dimension(score: DimensionScore) -> dict[str, object]:
    """Summarize one dimension's score."""
    return {
        "dimension": score.dimension,
        "score": score.score,
        "grade": score.grade,
        "weight": score.weight,
        "findings_count": score.findings_count,
    }


__all__ = ["build_sarif"]
