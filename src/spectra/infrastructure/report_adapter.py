"""Report rendering adapter — implements ReportPort using Jinja2.

Transforms an ``AnalysisReport`` into a self-contained HTML file with:
- Executive summary and spectrum bar
- Per-dimension score breakdown
- Severity-sorted findings list
- VC due diligence frameworks (OWASP, SOC 2, issue concentration, etc.)
- Investment readiness score

Capability #56 — dual-mode classification:
The renderer picks ``report_confidential.html.j2`` (default — full
findings + watermark + DLP meta tag) or ``report_public.html.j2``
(strictly redacted summary) based on ``report.classification``.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from datetime import UTC, datetime
from importlib.resources import as_file, files
from pathlib import Path

import jinja2

from spectra import __version__ as _SPECTRA_VERSION  # noqa: N812
from spectra.adapters.brand import dim_label
from spectra.adapters.compliance_mapping import nist_csf_mapping, owasp_mapping, pci_dss_mapping, soc2_mapping
from spectra.adapters.report_benchmarks import benchmark_context, roi_comparison
from spectra.adapters.report_figures import (
    DIMENSIONS_ORDER,
    bar_class,
    coverage_summary,
    critical_count,
    executive_summary,
    grade_class,
    ordered_dimensions,
    separate_strengths,
    sort_by_severity,
    spectrum_segments,
    tech_debt_summary,
    top_findings,
)
from spectra.adapters.risk_metrics import due_diligence_metrics
from spectra.adapters.safe_write import write_output
from spectra.entities.disclaimer import disclaimer_payload
from spectra.entities.models import AnalysisReport


def _resolve_template_dir() -> Path:
    """Resolve the templates directory shipped inside the spectra package.

    Uses importlib.resources so the template is found whether spectra was
    installed via wheel, sdist, editable mode, or run from a checkout.
    Falls back to a filesystem path so jinja2.FileSystemLoader works.
    """
    resource = files("spectra") / "templates"
    with as_file(resource) as concrete_path:
        return Path(concrete_path)


_TEMPLATE_DIR = _resolve_template_dir()

_BADGE_COLOR: dict[str, str] = {
    "A": "22C55E",
    "B": "06B6D4",
    "C": "F59E0B",
    "D": "EF4444",
    "F": "EF4444",
}


# ── Classification — Capability #56 ──────────────────────────

_CLASSIFICATION_TEMPLATES: dict[str, str] = {
    "confidential": "report_confidential.html.j2",
    "public": "report_public.html.j2",
}
"""Template filename per ``AnalysisReport.classification`` literal."""

_CLASSIFICATION_FILENAME_SUFFIX: dict[str, str] = {
    "confidential": "report-confidential",
    "public": "report-public",
}
"""Output filename stem per classification (capability #56 §8)."""


def _actor_id_hash() -> str:
    """Stable, non-identifying actor hash for the watermark.

    Capability #56 §3 requires the CONFIDENTIAL watermark to identify the
    actor for deterrent value while never embedding the raw username,
    email, or process UID. We blake2b-hash the effective UID + login name
    + machine hostname into 8 hex chars — enough entropy to deter casual
    forwarding, no PII to leak.
    """
    parts = [
        os.environ.get("USER", os.environ.get("USERNAME", "anonymous")),
        os.environ.get("HOSTNAME", os.environ.get("COMPUTERNAME", "host")),
        str(getattr(os, "geteuid", lambda: 0)()),
    ]
    digest = hashlib.blake2b("|".join(parts).encode("utf-8"), digest_size=4)
    return digest.hexdigest()


def _watermark_payload(report: AnalysisReport) -> dict[str, str]:
    """Build the watermark text payload for the HTML template.

    Confidential watermark surfaces actor + timestamp for deterrent value.
    Public watermark surfaces only the Spectra version so the redacted
    summary is identifiable as a Spectra artifact at a glance.
    """
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    if report.classification == "public":
        return {
            "text": f"Public summary — Spectra v{_SPECTRA_VERSION}",
            "timestamp": timestamp,
            "actor_id_hash": "",
        }
    return {
        "text": (f"CONFIDENTIAL — Spectra report — {timestamp} — {_actor_id_hash()}"),
        "timestamp": timestamp,
        "actor_id_hash": _actor_id_hash(),
    }


def classification_filename(output_path: str, classification: str) -> str:
    """Suffix the output filename with the classification mode.

    ``spectra-report.html`` becomes ``spectra-report-confidential.html`` /
    ``spectra-report-public.html`` so both modes can coexist on disk
    without overwriting each other.
    """
    suffix = _CLASSIFICATION_FILENAME_SUFFIX[classification]
    path = Path(output_path)
    stem = path.stem
    if stem.endswith(("-confidential", "-public")):
        # Strip an existing classification suffix so re-runs are idempotent.
        stem = stem.rsplit("-", 1)[0]
    new_stem = f"{stem}-{suffix.split('-', 1)[1]}" if "-" in suffix else f"{stem}-{suffix}"
    return str(path.with_name(f"{new_stem}{path.suffix}"))


def _public_dimension_summaries(report: AnalysisReport) -> list[dict[str, object]]:
    """Build the dimension rows of the public summary, without any finding."""
    return [
        {
            "label": dim_label(ds.dimension),
            "score": round(ds.score),
            "grade": ds.grade,
            "weight_pct": round(ds.weight * 100),
            "findings_count": ds.findings_count,
            "grade_class": grade_class(ds.grade),
        }
        for ds in ordered_dimensions(report)
    ]


def _public_figures(report: AnalysisReport) -> dict[str, object]:
    """Collect what only the redacted public summary shows.

    No finding goes in: only the overall grade, the scores per dimension
    and aggregate counts.
    """
    return {"spectra_version": _SPECTRA_VERSION, "dimension_summaries": _public_dimension_summaries(report)}


def _confidential_figures(report: AnalysisReport) -> dict[str, object]:
    """Collect what only the full confidential report shows."""
    strengths, issues = separate_strengths(report.findings)
    return {
        "summary": executive_summary(report),
        "top_findings": top_findings(report.findings),
        "tech_debt": tech_debt_summary(report.findings),
        "strengths": strengths,
        "filtered_findings": issues,
        "coverage": coverage_summary(report),
        "dd_compliance": owasp_mapping(report.findings),
        "soc2": soc2_mapping(report.findings),
        "pci_dss": pci_dss_mapping(report.findings),
        "nist_csf": nist_csf_mapping(report.findings),
        **due_diligence_metrics(report),
        "roi": roi_comparison(report),
        "validated_count": sum(1 for f in report.findings if f.validated_by_critique),
        "total_count": len(report.findings),
    }


# ── Report Adapter Class ─────────────────────────────────────


class ReportAdapter:
    """Renders analysis reports to HTML via Jinja2.

    Loads the ``report.html.j2`` template and injects helper functions
    as Jinja2 globals for use in template expressions.
    """

    def __init__(self, template_dir: Path = _TEMPLATE_DIR) -> None:
        """Initialize the report renderer.

        Args:
            template_dir: Directory containing Jinja2 templates.
        """
        self._env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(template_dir)),
            autoescape=True,
        )
        self._env.globals["_grade_class"] = grade_class
        self._env.globals["_bar_class"] = bar_class
        self._env.globals["_dim_label"] = dim_label
        self._env.globals["_critical_count"] = critical_count
        self._env.globals["_sort_by_severity"] = sort_by_severity
        self._env.globals["dimensions_order"] = DIMENSIONS_ORDER

    def render(self, report: AnalysisReport, output_path: str) -> str:
        """Render the analysis report to an HTML file.

        The classification on ``report`` selects the template:
        ``report_confidential.html.j2`` (full findings, CONFIDENTIAL
        watermark, DLP meta tag) or ``report_public.html.j2`` (redacted
        summary suitable for sharing). See capability #56.

        Returns:
            The output path string.
        """
        figures = _public_figures(report) if report.classification == "public" else _confidential_figures(report)
        template = self._env.get_template(_CLASSIFICATION_TEMPLATES[report.classification])
        write_output(output_path, template.render(**self._shared_figures(report), **figures))
        return output_path

    def _shared_figures(self, report: AnalysisReport) -> dict[str, object]:
        """Collect what both templates show."""
        return {
            "report": report,
            "spectrum_segments": spectrum_segments(report),
            "badge_svg": self.render_badge(report),
            "benchmark": benchmark_context(report),
            "csp_nonce": secrets.token_urlsafe(32),
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            "disclaimer": disclaimer_payload(),
            "watermark": _watermark_payload(report),
        }

    def render_badge(self, report: AnalysisReport) -> str:
        """Render an inline SVG badge (shields.io style) for the overall grade."""
        grade = report.score_card.overall_grade
        score = round(report.score_card.overall_score)
        grade_color = _BADGE_COLOR.get(grade[0], "6B7280")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="160"'
            f' height="20">'
            f'<rect width="80" height="20" rx="3" fill="#555"/>'
            f'<rect x="80" width="80" height="20" rx="3" fill="'
            f'#{grade_color}"/>'
            f'<text x="40" y="14" fill="#fff" text-anchor="middle"'
            f' font-size="11" font-family="Verdana">Spectra</text>'
            f'<text x="120" y="14" fill="#fff" text-anchor="middle"'
            f' font-size="11" font-family="Verdana">'
            f"{grade} {score}/100</text></svg>"
        )
