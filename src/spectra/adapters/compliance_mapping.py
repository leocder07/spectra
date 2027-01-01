"""Map findings to OWASP, SOC 2, PCI DSS and NIST CSF for the HTML report."""

from __future__ import annotations

import re
from typing import TypedDict

from spectra.adapters.compliance_controls import (
    NIST_CSF_CONTROLS,
    OWASP_2021_CATEGORIES,
    OWASP_2025_CATEGORIES,
    PCI_DSS_CONTROLS,
    SOC2_CONTROLS,
    SOC2_CRITERIA,
    CcCategory,
    CcSubControl,
    Soc2Criterion,
)
from spectra.adapters.report_figures import severity_distribution
from spectra.entities.models import Finding


class _CcControlResult(TypedDict):
    """One control and how many findings affect it."""

    id: str
    desc: str
    affected: bool
    finding_count: int


class _CcCategoryResult(TypedDict):
    """One compliance category and the controls that findings affect."""

    id: str
    title: str
    controls: list[_CcControlResult]
    affected_count: int
    total_count: int
    finding_count: int
    has_critical: bool


# The prompts ask for the 2021 list, so a code without a year means that one.
_OWASP_RE = re.compile(r"\b(A0[1-9]|A10)(?::(20\d\d))?\b", re.IGNORECASE)
_CWE_RE = re.compile(r"CWE-(\d{1,5})\b")


def _extract_owasp_hits(findings: tuple[Finding, ...], edition: str) -> set[str]:
    """Return the codes findings cite from one edition of the OWASP Top 10.

    The same code names another category in each edition.
    """
    hits: set[str] = set()
    for f in findings:
        cited = _OWASP_RE.findall(f"{f.description} {f.recommendation}")
        hits.update(code for code, year in cited if (year or "2021") == edition)
    return hits


def _build_owasp_coverage(
    categories: dict[str, str],
    hits: set[str],
) -> list[dict[str, str | bool]]:
    """Build coverage list for a single OWASP edition."""
    normalized = {o.upper() for o in hits}
    coverage: list[dict[str, str | bool]] = []
    for code, label in categories.items():
        covered = code.upper() in normalized
        coverage.append({"code": code, "label": label, "covered": covered})
    return coverage


def owasp_mapping(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Extract OWASP Top 10 (2021 and 2025) and CWE references from findings."""
    cwes: set[str] = set()
    for f in findings:
        cwes.update(_CWE_RE.findall(f"{f.description} {f.recommendation}"))
    cov_2021 = _build_owasp_coverage(OWASP_2021_CATEGORIES, _extract_owasp_hits(findings, "2021"))
    cov_2025 = _build_owasp_coverage(OWASP_2025_CATEGORIES, _extract_owasp_hits(findings, "2025"))
    return {
        "owasp_coverage": cov_2021,
        "owasp_2025_coverage": cov_2025,
        "owasp_covered_count": sum(1 for o in cov_2021 if o["covered"]),
        "owasp_2025_covered_count": sum(1 for o in cov_2025 if o["covered"]),
        "owasp_total": len(OWASP_2021_CATEGORIES),
        "owasp_2025_total": len(OWASP_2025_CATEGORIES),
        "cwes": sorted(cwes, key=int),
    }


# ── SOC 2 Trust Service Criteria Mapping ─────────────────────


def _matches_soc2_criterion(
    finding: Finding,
    criterion: Soc2Criterion,
) -> bool:
    """Check if a finding maps to a SOC 2 trust service criterion."""
    if finding.dimension not in criterion["dimensions"]:
        return False
    text = f"{finding.title} {finding.description}".lower()
    return any(kw in text for kw in criterion["keywords"])


def _match_finding_to_cc(
    finding: Finding,
    control: CcSubControl,
    dimensions: tuple[str, ...],
) -> bool:
    """Check if a finding matches a specific CC sub-control."""
    if finding.dimension not in dimensions:
        return False
    text = f"{finding.title} {finding.description}".lower()
    return any(kw in text for kw in control["keywords"])


def _evaluate_cc_controls(
    findings: tuple[Finding, ...],
    cc_data: CcCategory,
) -> list[_CcControlResult]:
    """Evaluate each sub-control within a CC category."""
    dims = cc_data["dimensions"]
    results: list[_CcControlResult] = []
    for ctrl in cc_data["controls"]:
        matched = sum(1 for f in findings if _match_finding_to_cc(f, ctrl, dims))
        results.append(
            {
                "id": ctrl["id"],
                "desc": ctrl["desc"],
                "affected": matched > 0,
                "finding_count": matched,
            }
        )
    return results


def _cc_category_finding_count(
    findings: tuple[Finding, ...],
    cc_data: CcCategory,
) -> int:
    """Count unique findings matching any control in a CC category."""
    dims = cc_data["dimensions"]
    count = 0
    for f in findings:
        if f.dimension not in dims:
            continue
        text = f"{f.title} {f.description}".lower()
        for ctrl in cc_data["controls"]:
            if any(kw in text for kw in ctrl["keywords"]):
                count += 1
                break
    return count


def _cc_has_critical(
    findings: tuple[Finding, ...],
    cc_data: CcCategory,
) -> bool:
    """Check if any critical finding matches a CC category."""
    dims = cc_data["dimensions"]
    for f in findings:
        if f.severity != "critical" or f.dimension not in dims:
            continue
        text = f"{f.title} {f.description}".lower()
        for ctrl in cc_data["controls"]:
            if any(kw in text for kw in ctrl["keywords"]):
                return True
    return False


def _build_cc_category(
    findings: tuple[Finding, ...],
    cc_id: str,
    cc_data: CcCategory,
) -> _CcCategoryResult:
    """Build the affected-controls data for a single category."""
    ctrl_results = _evaluate_cc_controls(findings, cc_data)
    fc = _cc_category_finding_count(findings, cc_data)
    return {
        "id": cc_id,
        "title": cc_data["title"],
        "controls": ctrl_results,
        "affected_count": sum(1 for c in ctrl_results if c["affected"]),
        "total_count": len(ctrl_results),
        "finding_count": fc,
        "has_critical": _cc_has_critical(findings, cc_data),
    }


def _build_tsc_criteria(
    findings: tuple[Finding, ...],
) -> list[dict[str, object]]:
    """Build old-format TSC criteria for backward compatibility."""
    results: list[dict[str, object]] = []
    for key, criterion in SOC2_CRITERIA.items():
        matched = [f for f in findings if _matches_soc2_criterion(f, criterion)]
        sev = severity_distribution(tuple(matched))
        results.append(
            {
                "key": key,
                "label": criterion["label"],
                "finding_count": len(matched),
                "severity_counts": sev,
                "has_critical": sev.get("critical", 0) > 0,
            }
        )
    return results


def _control_mapping(
    findings: tuple[Finding, ...],
    categories: dict[str, CcCategory],
) -> dict[str, object]:
    """List the controls of one framework that findings affect.

    No percentage: a scan can show problems that touch a control, but the
    absence of findings does not show that a control is met.
    """
    results = [_build_cc_category(findings, key, data) for key, data in categories.items()]
    return {
        "cc_categories": results,
        "total_mapped": sum(c["finding_count"] for c in results),
        "total_controls": sum(c["total_count"] for c in results),
        "affected_controls": sum(c["affected_count"] for c in results),
    }


def soc2_mapping(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Map findings to SOC 2 CC controls and TSC categories."""
    return {"criteria": _build_tsc_criteria(findings), **_control_mapping(findings, SOC2_CONTROLS)}


def pci_dss_mapping(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Map findings to PCI DSS 4.0 Requirement 6 controls."""
    return _control_mapping(findings, PCI_DSS_CONTROLS)


def nist_csf_mapping(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Map findings to NIST CSF 2.0 function controls."""
    return _control_mapping(findings, NIST_CSF_CONTROLS)


__all__ = ["nist_csf_mapping", "owasp_mapping", "pci_dss_mapping", "soc2_mapping"]
