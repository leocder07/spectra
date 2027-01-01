"""Due diligence metrics derived from findings.

Issue concentration, licenses, complexity, dependency risk, and the
investment readiness score that combines them.
"""

from __future__ import annotations

import re
from collections import Counter

from spectra.entities.models import AnalysisReport, Finding

# ── License Detection ────────────────────────────────────────

_LICENSE_RE = re.compile(
    r"(?<![\w-])(?:MIT|Apache[- ]2\.0|GPL[- ]?[23](?:\.\d)?|BSD[- ]?[23]|ISC|"
    r"LGPL[- ]?[23](?:\.\d)?|MPL[- ]?2\.0|AGPL[- ]?3(?:\.\d)?|"
    r"Unlicense|WTFPL|CC0|Proprietary|BSL[- ]?1\.\d)"
    # No further letters, except the endings that full license names have.
    r"(?!(?!-(?:Clause|only|or-later|licensed|1\.0)\b)[\w-])",
    re.IGNORECASE,
)

# ── Complexity Detection ─────────────────────────────────────

_COMPLEXITY_RE = re.compile(
    r"(?:cyclomatic|cognitive)\s+complexity[\s:]*(\d{1,4})\b",
    re.IGNORECASE,
)
_HIGH_COMPLEXITY_RE = re.compile(
    r"(?:high|excessive|complex)\s+(?:cyclomatic|cognitive|complexity)",
    re.IGNORECASE,
)

# ── Dependency Risk Keywords ─────────────────────────────────

_DEP_RISK_KEYWORDS: dict[str, int] = {
    "outdated": 15,
    "deprecated": 20,
    "vulnerable": 25,
    "unmaintained": 20,
    "end of life": 25,
    "eol": 25,
    "no longer maintained": 20,
    "known vulnerability": 25,
    "cve": 20,
    "security advisory": 15,
    "pinned": 5,
    "unpinned": 10,
    "lock file": 5,
    "transitive": 10,
}


# ── Issue Concentration Analysis ─────────────────────────────


def _compute_file_concentration(
    findings: tuple[Finding, ...],
) -> list[dict[str, object]]:
    """Rank files by finding count (top 10 hotspots)."""
    file_counts: Counter[str] = Counter()
    for f in findings:
        file_counts[f.location.file_path] += 1
    return [{"file": path, "count": count} for path, count in file_counts.most_common(10)]


def issue_concentration(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Compute issue concentration from findings distribution across files."""
    if not findings:
        return {"score": 100, "rating": "healthy", "hotspots": []}
    file_counts = Counter(f.location.file_path for f in findings)
    concentration = _concentration(list(file_counts.values()))
    return {
        "score": max(0, round(100 - (concentration * 100))),
        "rating": _concentration_rating(concentration),
        "concentration": round(concentration, 3),
        "unique_files": len(file_counts),
        "total_issues": len(findings),
        "hotspots": _compute_file_concentration(findings),
    }


def _concentration(counts: list[int]) -> float:
    """Chance that two findings share a file: 0 = all apart, 1 = all in one."""
    total = sum(counts)
    if total < 2:
        return 0.0
    return sum(c * (c - 1) for c in counts) / (total * (total - 1))


def _concentration_rating(concentration: float) -> str:
    """Map the concentration to a human-readable risk rating."""
    if concentration < 0.3:
        return "healthy"
    if concentration < 0.5:
        return "moderate"
    if concentration < 0.7:
        return "concerning"
    return "critical"


# ── License Compliance ───────────────────────────────────────


def license_compliance(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Extract license mentions from findings and flag risks."""
    mentions = [mention for f in findings for mention in _license_mentions(f)]
    license_hits = Counter(mention["license"] for mention in mentions)
    return {
        "licenses_found": dict(license_hits.most_common()),
        "total_mentions": len(mentions),
        "unique_licenses": len(license_hits),
        "copyleft_risk": _detect_copyleft_risk(license_hits),
        "flagged": mentions[:20],
    }


def _license_mentions(f: Finding) -> list[dict[str, str]]:
    """List every license one finding names."""
    names = _LICENSE_RE.findall(f"{f.title} {f.description} {f.recommendation}")
    return [
        {
            "license": name.upper().replace(" ", "-"),
            "finding_id": f.id,
            "title": f.title,
            "severity": f.severity,
        }
        for name in names
    ]


def _detect_copyleft_risk(
    license_hits: Counter[str],
) -> dict[str, object]:
    """Identify copyleft licenses that may restrict distribution."""
    copyleft_patterns = {"GPL", "AGPL", "LGPL"}
    found: list[str] = [lic for lic in license_hits if any(cp in lic for cp in copyleft_patterns)]
    return {
        "has_copyleft": len(found) > 0,
        "copyleft_licenses": found,
        "risk_level": "high" if found else "none",
    }


# ── Code Complexity Indicators ───────────────────────────────


def complexity_indicators(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Extract cyclomatic/cognitive complexity signals from findings."""
    scores: list[int] = []
    complex_files: list[dict[str, object]] = []
    for f in findings:
        text = f"{f.title} {f.description} {f.recommendation}"
        scores.extend(int(s) for s in _COMPLEXITY_RE.findall(text))
        if _HIGH_COMPLEXITY_RE.search(text):
            complex_files.append({"file": f.location.file_path, "title": f.title, "severity": f.severity})
    return {
        "mentioned_scores": sorted(scores, reverse=True)[:20],
        "max_complexity": max(scores, default=0),
        "avg_complexity": _safe_avg(scores),
        "high_complexity_count": len(complex_files),
        "high_complexity_files": complex_files[:10],
        "risk_level": _complexity_risk_level(scores),
    }


def _safe_avg(values: list[int]) -> float:
    """Compute average, returning 0.0 for empty lists."""
    if not values:
        return 0.0
    return round(sum(values) / len(values), 1)


def _complexity_risk_level(scores: list[int]) -> str:
    """Categorize overall complexity risk from extracted scores."""
    if not scores:
        return "unknown"
    max_score = max(scores)
    if max_score > 30:
        return "critical"
    if max_score > 20:
        return "high"
    if max_score > 10:
        return "moderate"
    return "low"


# ── Dependency Risk Score ────────────────────────────────────


def dependency_risk_score(findings: tuple[Finding, ...]) -> dict[str, object]:
    """Aggregate dependency risk from dependency agent findings."""
    dep_findings = [f for f in findings if f.dimension == "maintainability"]
    if not dep_findings:
        dep_findings = [f for f in findings if f.agent_role == "dependency"]
    signals = [signal for f in dep_findings for signal in _dep_risk_signals(f)]
    severity_penalty = _dep_severity_penalty(dep_findings)
    raw_score = min(100, sum(_DEP_RISK_KEYWORDS[keyword] for keyword, _ in signals) + severity_penalty)
    return {
        "score": raw_score,
        "rating": _dep_risk_rating(raw_score),
        "total_dep_findings": len(dep_findings),
        "risk_signals": [
            {"keyword": keyword, "weight": _DEP_RISK_KEYWORDS[keyword], "finding_id": finding_id}
            for keyword, finding_id in signals[:15]
        ],
        "severity_penalty": severity_penalty,
    }


def _dep_risk_signals(f: Finding) -> list[tuple[str, str]]:
    """Pair each risk keyword in one finding with the finding's id."""
    text = f"{f.title} {f.description} {f.recommendation}".lower()
    return [(keyword, f.id) for keyword in _DEP_RISK_KEYWORDS if keyword in text]


def _dep_severity_penalty(findings: list[Finding]) -> int:
    """Compute penalty points from finding severity counts."""
    penalty = 0
    for f in findings:
        if f.severity == "critical":
            penalty += 20
        elif f.severity == "high":
            penalty += 10
        elif f.severity == "medium":
            penalty += 5
    return min(50, penalty)


def _dep_risk_rating(score: int) -> str:
    """Map numeric dependency risk to a human-readable rating."""
    if score < 20:
        return "low"
    if score < 40:
        return "moderate"
    if score < 60:
        return "elevated"
    if score < 80:
        return "high"
    return "critical"


# ── Investment Readiness Score ───────────────────────────────

# Weights for each DD metric contributing to investment readiness
# (relative shares, normalized below so they add up to 1).
_IR_SHARES: dict[str, float] = {
    "overall_score": 25,
    "security_posture": 20,
    "issue_concentration": 10,
    "dependency_risk": 10,
    "complexity": 10,
    "license_compliance": 10,
    "critical_findings": 5,
}
_IR_WEIGHTS: dict[str, float] = {key: share / sum(_IR_SHARES.values()) for key, share in _IR_SHARES.items()}


def due_diligence_metrics(report: AnalysisReport) -> dict[str, dict[str, object]]:
    """Compute every metric of this module, keyed by its name in the template."""
    metrics = {
        "issue_concentration": issue_concentration(report.findings),
        "license_compliance": license_compliance(report.findings),
        "complexity": complexity_indicators(report.findings),
        "dependency_risk": dependency_risk_score(report.findings),
    }
    return {**metrics, "investment_readiness": investment_readiness_score(report, metrics)}


def investment_readiness_score(report: AnalysisReport, metrics: dict[str, dict[str, object]]) -> dict[str, object]:
    """Combine the other due diligence metrics into one score (0-100)."""
    components = _ir_component_scores(report, metrics)
    weighted = sum(components[k] * _IR_WEIGHTS[k] for k in _IR_WEIGHTS)
    final = round(min(100, max(0, weighted)), 1)
    return {
        "score": final,
        "rating": _ir_rating(final),
        "components": components,
        "weights": _IR_WEIGHTS,
    }


def _as_float(value: object, default: float = 0.0) -> float:
    """Coerce a dict-sourced value to float, falling back to ``default``."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    return default


def _ir_component_scores(report: AnalysisReport, metrics: dict[str, dict[str, object]]) -> dict[str, float]:
    """Compute individual component scores for investment readiness."""
    return {
        "overall_score": report.score_card.overall_score,
        "security_posture": _security_posture_score(report),
        "issue_concentration": _as_float(metrics["issue_concentration"].get("score", 50), 50.0),
        "dependency_risk": max(0.0, 100 - _as_float(metrics["dependency_risk"].get("score", 0))),
        "complexity": _complexity_component_score(metrics["complexity"]),
        "license_compliance": _license_component_score(metrics["license_compliance"]),
        "critical_findings": _critical_findings_score(report),
    }


def _security_posture_score(report: AnalysisReport) -> float:
    """Extract security dimension score, defaulting to 50."""
    for d in report.score_card.dimensions:
        if d.dimension == "security":
            return d.score
    return 50.0


def _complexity_component_score(
    complexity: dict[str, object],
) -> float:
    """Convert complexity risk level to a 0-100 score."""
    level = str(complexity.get("risk_level", "unknown"))
    mapping = {"low": 90, "moderate": 70, "high": 40, "critical": 15}
    return float(mapping.get(level, 50))


def _license_component_score(
    license_data: dict[str, object],
) -> float:
    """Score license compliance (100 = clean, penalize copyleft)."""
    copyleft = license_data.get("copyleft_risk", {})
    if isinstance(copyleft, dict) and copyleft.get("has_copyleft"):
        return 40.0
    return 95.0


def _critical_findings_score(report: AnalysisReport) -> float:
    """Penalize for critical findings (each deducts 15 points from 100)."""
    crit = report.critical_finding_count()
    return max(0.0, 100.0 - (crit * 15.0))


def _ir_rating(score: float) -> str:
    """Map investment readiness score to a VC-facing rating."""
    if score >= 85:
        return "investment-ready"
    if score >= 70:
        return "near-ready"
    if score >= 50:
        return "needs-work"
    if score >= 30:
        return "significant-gaps"
    return "not-ready"


__all__ = [
    "complexity_indicators",
    "dependency_risk_score",
    "due_diligence_metrics",
    "investment_readiness_score",
    "issue_concentration",
    "license_compliance",
]
