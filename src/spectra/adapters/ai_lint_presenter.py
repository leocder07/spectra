"""Render ``spectra ai-lint`` results as text, JSON or SARIF 2.1.0.

Layer 3. Finding text is sanitised in the use case; the text renderer
also escapes Rich markup so a crafted path cannot inject console markup.
"""

from __future__ import annotations

import json
from collections import Counter
from urllib.parse import quote

from rich.console import Console
from rich.markup import escape

from spectra import __version__
from spectra.adapters.brand import AMBER, GREEN, RED, VIOLET
from spectra.entities.ai_lint import AgentScanFinding, AgentScanReport
from spectra.use_cases.ai_lint_rules import ALL_RULES, Rule

_SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_SARIF_LEVEL = {"critical": "error", "high": "error", "medium": "warning", "low": "note", "info": "note"}
_SECURITY_SEVERITY = {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "3.0", "info": "0.0"}
_INFO_URI = "https://github.com/leocder07/spectra/blob/main/docs/ai-lint.md"
_SEVERITY_COLOR = {"critical": RED, "high": RED, "medium": AMBER, "low": VIOLET, "info": VIOLET}


def render_text(report: AgentScanReport, console: Console) -> None:
    """Print a human-readable summary to ``console``.

    Lines are never wrapped: in a GitHub Actions log, wrapping could move an
    attacker's ``::command::`` from mid-line to the start of a line, where the
    runner would execute it.
    """
    for finding in report.findings:
        _print_finding(finding, console)
    if report.unanalysed:
        console.print(f"  [{VIOLET}]▸[/] present but not analysed by this version:")
        for path in report.unanalysed:
            console.print(f"      {escape(path)}", soft_wrap=True)
    count = len(report.findings)
    mark = f"[{GREEN}]✓[/]" if count == 0 else f"[{RED}]✗[/]"
    console.print(f"  {mark} {count} finding(s) in {report.files_scanned} file(s)")


def _print_finding(finding: AgentScanFinding, console: Console) -> None:
    color = _SEVERITY_COLOR[finding.severity]
    location = escape(f"{finding.file_path}:{finding.line}")
    console.print(f"  [{color}]{finding.severity:<8}[/] {location}  {escape(finding.rule_id)}", soft_wrap=True)
    console.print(f"           {escape(finding.title)}", soft_wrap=True)
    console.print(f"           [dim]{escape(finding.evidence)}[/]", soft_wrap=True)


def render_json(report: AgentScanReport) -> str:
    """Return the report as indented JSON."""
    return json.dumps(report.model_dump(mode="json"), indent=2)


def render_sarif(report: AgentScanReport) -> str:
    """Return the report as a SARIF 2.1.0 log for GitHub code scanning."""
    run = {
        "tool": {"driver": _driver()},
        "results": [_sarif_result(f) for f in report.findings],
    }
    log = {"$schema": _SARIF_SCHEMA, "version": "2.1.0", "runs": [run]}
    return json.dumps(log, indent=2)


def render_unscored_summary(report: AgentScanReport, console: Console) -> None:
    """Print the one-line ai-lint tally shown under the ``analyze`` scorecard."""
    waived = f", {report.waived_count} waived" if report.waived_count else ""
    if not report.findings:
        console.print(f"  [{GREEN}]✓[/] ai-lint: no findings in {report.files_scanned} file(s){waived} (not scored)")
        return
    counts: Counter[str] = Counter(f.severity for f in report.findings)
    tally = ", ".join(f"{counts[s]} {s}" for s in _SEVERITY_COLOR if counts[s])
    console.print(f"  [{AMBER}]⚠[/] ai-lint: {tally}{waived} (not scored)")


def unscored_sarif(report: AgentScanReport | None) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Return the SARIF ``(rules, results)`` that ``analyze`` adds for ai-lint."""
    if report is None:
        return [], []
    return [_sarif_rule(rule) for rule in ALL_RULES], [_unscored_result(f) for f in report.findings]


def _unscored_result(finding: AgentScanFinding) -> dict[str, object]:
    text = f"ai-lint (not scored): {finding.title}. Evidence: {finding.evidence}"
    return {
        **_sarif_result(finding),
        "message": {"text": text},
        "properties": {"source": "ai-lint", "scored": False, "severity": finding.severity},
    }


def _driver() -> dict[str, object]:
    return {
        "name": "spectra-ai-lint",
        "version": __version__,
        "informationUri": _INFO_URI,
        "rules": [_sarif_rule(rule) for rule in ALL_RULES],
    }


def _sarif_rule(rule: Rule) -> dict[str, object]:
    return {
        "id": rule.rule_id,
        "name": rule.rule_id,
        "shortDescription": {"text": rule.title},
        "help": {"text": rule.recommendation},
        "helpUri": rule.reference,
        "defaultConfiguration": {"level": _SARIF_LEVEL[rule.severity]},
        "properties": {"security-severity": _SECURITY_SEVERITY[rule.severity], "tags": ["security", "ai-agents"]},
    }


def _sarif_result(finding: AgentScanFinding) -> dict[str, object]:
    location = {
        "physicalLocation": {
            "artifactLocation": {"uri": quote(finding.file_path, safe="/")},
            "region": {"startLine": finding.line},
        }
    }
    return {
        "ruleId": finding.rule_id,
        "level": _SARIF_LEVEL[finding.severity],
        "message": {"text": f"{finding.title}. Evidence: {finding.evidence}"},
        "locations": [location],
    }


__all__ = ["render_json", "render_sarif", "render_text", "render_unscored_summary", "unscored_sarif"]
