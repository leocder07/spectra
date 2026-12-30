"""JSON form of an ``AnalysisReport``, including the public-mode redaction."""

from __future__ import annotations

from typing import TYPE_CHECKING

from spectra.entities.disclaimer import disclaimer_payload

if TYPE_CHECKING:
    from spectra.entities.models import AnalysisReport


def build_json_payload(report: AnalysisReport) -> dict[str, object]:
    """Build the JSON output payload with the indicative-analysis disclaimer.

    The disclaimer is a top-level data field so SAST consumers and
    machine pipelines see it natively. It is always present and cannot
    be dismissed (UI dismissal is HTML-only).

    Capability #56 — when ``report.classification == "public"``, every
    individual finding and the cross-cutting insights are stripped from
    the payload before serialization. The score card, dimension counts,
    and scan metadata survive so consumers can still ingest aggregate
    metrics. Confidential mode keeps everything.

    Args:
        report: Completed analysis report.

    Returns:
        Dict ready for ``json.dumps`` — disclaimer first, then report fields.
    """
    body = report.model_dump(mode="json")
    if report.classification == "public":
        body = _redact_public_payload(body)
    return {
        "disclaimer": disclaimer_payload(),
        **body,
    }


def _redact_public_payload(body: dict[str, object]) -> dict[str, object]:
    """Drop individual findings + cross-cutting insights for public mode.

    Capability #56 §4 — public reports keep only aggregate signal:
    overall grade + per-dimension scores + counts + scan metadata. Every
    individual finding (titles, descriptions, file paths, code snippets,
    recommendations) is removed before serialization so a public report
    cannot be reverse-engineered into a vulnerability intel feed.
    """
    redacted = dict(body)
    redacted["findings"] = []
    redacted["cross_cutting_insights"] = []
    redacted["ai_lint"] = None
    redacted["dependency_audit"] = None
    return redacted


__all__ = ["build_json_payload"]
