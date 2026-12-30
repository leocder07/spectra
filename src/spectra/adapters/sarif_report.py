"""SARIF v2.1.0 form of an ``AnalysisReport`` for the GitHub Security tab."""

from __future__ import annotations

from typing import TYPE_CHECKING

from spectra import __version__ as _SPECTRA_VERSION  # noqa: N812
from spectra.adapters.ai_lint_presenter import unscored_sarif
from spectra.entities.disclaimer import disclaimer_payload

if TYPE_CHECKING:
    from spectra.entities.models import AnalysisReport

_SARIF_SEVERITY: dict[str, str] = {
    "critical": "error",
    "high": "error",
    "medium": "warning",
    "low": "note",
    "info": "note",
}


def _sarif_disclaimer_notification() -> dict[str, object]:
    """SARIF ``notification`` carrying the indicative-analysis disclaimer.

    Uses level=``note`` and a ``descriptor.helpUri`` that points at the
    docs anchor — the standard SARIF mechanism for surfacing tool-level
    advisories to consumers.
    """
    payload = disclaimer_payload()
    return {
        "level": "note",
        "message": {"text": payload["text"]},
        "descriptor": {
            "id": "spectra/disclaimer/indicative-analysis",
            "name": "IndicativeAnalysis",
            "shortDescription": {"text": "Indicative analysis — not auditor-grade evidence."},
            "helpUri": payload["url"],
        },
    }


def build_sarif(report: AnalysisReport) -> dict[str, object]:
    """Build SARIF v2.1.0 output for GitHub Security tab integration.

    Capability #56 §7 — when ``report.classification == "public"`` the
    ``runs[0].results`` array is emptied (no findings shared in public
    mode) and the score summary surfaces under
    ``runs[0].properties.scoreCard``. Confidential SARIF is unchanged.

    Args:
        report: Completed analysis report.

    Returns:
        SARIF-compliant dictionary ready for JSON serialization.
    """
    is_public = report.classification == "public"
    ai_rules, ai_results = unscored_sarif(None if is_public else report.ai_lint)
    results = [] if is_public else [*_sarif_results(report), *ai_results]
    run_properties = _sarif_run_properties(report)
    return {
        "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/sarif-2.1/schema/sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "Spectra",
                        "version": _SPECTRA_VERSION,
                        "informationUri": "https://github.com/leocder07/spectra",
                        "rules": ai_rules,
                    },
                },
                "invocations": [
                    {
                        "executionSuccessful": True,
                        "notifications": [_sarif_disclaimer_notification()],
                    }
                ],
                "results": results,
                "properties": run_properties,
            }
        ],
    }


def _sarif_results(report: AnalysisReport) -> list[dict[str, object]]:
    """Map every finding to a SARIF result entry. Confidential mode only."""
    return [
        {
            "ruleId": f"spectra/{f.dimension}/{f.id}",
            "level": _SARIF_SEVERITY.get(f.severity, "note"),
            "message": {"text": f"{f.title}: {f.description}"},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": f.location.file_path},
                        "region": {"startLine": max(1, f.location.line_start)},
                    },
                }
            ],
            "properties": {
                "severity": f.severity,
                "dimension": f.dimension,
                "recommendation": f.recommendation,
                "estimatedHours": f.estimated_hours,
            },
        }
        for f in report.findings
    ]


def _sarif_run_properties(report: AnalysisReport) -> dict[str, object]:
    """Build the ``runs[0].properties`` block — classification + scoreCard.

    The score summary surfaces under ``properties.scoreCard`` so public
    reports still carry their grade for downstream ingestion (capability
    #56 §7) without exposing per-finding details.
    """
    score_card = {
        "overall_score": report.score_card.overall_score,
        "overall_grade": report.score_card.overall_grade,
        "total_findings": report.score_card.total_findings,
        "dimensions": [
            {
                "dimension": d.dimension,
                "score": d.score,
                "grade": d.grade,
                "weight": d.weight,
                "findings_count": d.findings_count,
            }
            for d in report.score_card.dimensions
        ],
    }
    return {
        "classification": report.classification,
        # Q2 #20: trust stamp surfaced in SARIF properties bag so GitHub
        # Code Scanning and other SAST consumers can tell whether the
        # adversarial CritiqueAgent check ran without parsing per-finding
        # metadata.
        "validation_status": report.validation_status,
        "scoreCard": score_card,
    }


__all__ = ["build_sarif"]
