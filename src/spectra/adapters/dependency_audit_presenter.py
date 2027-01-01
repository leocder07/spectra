"""Renders the unscored ``--check-deps`` section for terminal, SARIF and PR comments.

Layer 3. Package names, versions and advisory text were validated or
sanitised upstream; paths are sanitised here because they come from the repo.
"""

from __future__ import annotations

from collections import Counter
from typing import Final

from rich.console import Console
from rich.markup import escape

from spectra.adapters.brand import AMBER, GREEN
from spectra.entities.dependency_audit import DependencyAuditReport, DependencyFinding
from spectra.use_cases.ai_lint_text import sanitize_untrusted

_SEVERITIES: Final[tuple[str, ...]] = ("critical", "high", "medium", "low", "info", "unrated")
_SARIF_LEVEL: Final[dict[str, str]] = {"critical": "error", "high": "error", "low": "note", "info": "note"}
_PR_LIMIT: Final[int] = 10


def severity_label(finding: DependencyFinding) -> str:
    """Return the advisory's severity, or ``unrated`` when the feed gives none."""
    return finding.advisory.severity or "unrated"


def coverage_note(audit: DependencyAuditReport) -> str:
    """Say how much was checked, so a short list is never read as "all clean"."""
    if not audit.files_read and not audit.unread_files:
        return "no supported dependency files found"
    parts = [f"{audit.packages_checked} package version(s) checked"]
    if audit.unchecked:
        parts.append(f"{len(audit.unchecked)} not checked")
    if audit.unread_files:
        parts.append(f"{len(audit.unread_files)} file(s) not fully read")
    return ", ".join(parts)


def render_dependency_summary(audit: DependencyAuditReport, console: Console) -> None:
    """Print the one-line result shown under the ``analyze`` scorecard."""
    note = f"{coverage_note(audit)} (not scored)"
    if audit.status == "failed":
        console.print(f"  [{AMBER}]⚠[/] deps: {audit.error_code} advisory feed unreachable, nothing checked")
        return
    if audit.findings:
        counts = Counter(severity_label(f) for f in audit.findings)
        tally = ", ".join(f"{counts[s]} {s}" for s in _SEVERITIES if counts[s])
        console.print(f"  [{AMBER}]⚠[/] deps: {tally}; {escape(note)}")
        return
    is_clean = audit.status == "complete" and audit.packages_checked > 0
    mark = f"[{GREEN}]✓[/]" if is_clean else f"[{AMBER}]⚠[/]"
    console.print(f"  {mark} deps: no known vulnerabilities found; {escape(note)}")


def dependency_sarif(audit: DependencyAuditReport | None) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Return the SARIF ``(rules, results)`` that ``analyze`` adds for vulnerable dependencies."""
    if audit is None:
        return [], []
    results = [_sarif_result(f) for f in audit.findings]
    return [{"id": rule_id} for rule_id in dict.fromkeys(r["ruleId"] for r in results)], results


def _sarif_result(finding: DependencyFinding) -> dict[str, object]:
    package, advisory = finding.package, finding.advisory
    severity = severity_label(finding)
    fix = f" Fixed in {', '.join(advisory.fixed_versions)}." if advisory.fixed_versions else ""
    text = f"Dependency (not scored): {package.name} {package.version} is affected by {advisory.id}."
    location = {"artifactLocation": {"uri": package.file_path}, "region": {"startLine": 1}}
    return {
        "ruleId": f"spectra/vulnerable-dependency/{advisory.id}",
        "level": _SARIF_LEVEL.get(severity, "warning"),
        "message": {"text": f"{text}{fix} {advisory.summary}".strip()},
        "locations": [{"physicalLocation": location}],
        "partialFingerprints": {
            "spectraDependency/v1": f"{package.ecosystem}:{package.name}:{package.version}:{advisory.id}"
        },
        "properties": {"source": "osv", "scored": False, "severity": severity},
    }


def dependency_pr_comment_block(audit: DependencyAuditReport | None) -> list[str]:
    """List vulnerable dependencies for the PR comment.

    The advisory summary is left out because it is third-party text.
    """
    if audit is None or not audit.findings:
        return []
    top = audit.findings[:_PR_LIMIT]
    lines = ["", f"### Vulnerable dependencies ({len(audit.findings)}, not scored)", ""]
    lines.extend(_pr_line(f) for f in top)
    if len(audit.findings) > len(top):
        lines.extend(["", f"_+{len(audit.findings) - len(top)} more — see the full report artifact._"])
    lines.extend(["", f"_{coverage_note(audit)}._"])
    return lines


def _pr_line(finding: DependencyFinding) -> str:
    package, advisory = finding.package, finding.advisory
    fixed = ", ".join(f"`{_code(v)}`" for v in advisory.fixed_versions)
    fix = f", fixed in {fixed}" if fixed else ""
    label = "MALICIOUS" if advisory.is_malicious else severity_label(finding).upper()
    link = f"[{advisory.id}](https://osv.dev/vulnerability/{advisory.id})"
    where = f"`{_code(package.file_path)}`"
    return f"- **[{label}]** `{package.name}` {package.version}: {link}{fix} — {where}"


def _code(text: str) -> str:
    """Make ``text`` safe inside an inline code span."""
    return sanitize_untrusted(text).replace("`", "'")


__all__ = [
    "coverage_note",
    "dependency_pr_comment_block",
    "dependency_sarif",
    "render_dependency_summary",
    "severity_label",
]
