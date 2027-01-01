"""Pure policy gate (Capability #17 — RICE-65).

Evaluates a ``Policy`` against an ``AnalysisReport`` and returns a tuple
of ``Violation`` describing every rule that fired. Empty tuple means
the run passes the gate.

The composition root surfaces a non-empty result as ``SPEC-013``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from spectra.entities.models import Violation
from spectra.use_cases.ai_lint_rules import ALL_RULES, UNREADABLE

if TYPE_CHECKING:
    from spectra.entities.ai_lint import AgentScanFinding, AgentScanReport
    from spectra.entities.models import AnalysisReport, Finding, Policy


# Severity rank: 0 = info, 4 = critical. Used by the severity_gate check —
# a finding with rank >= gate_rank fails the gate.
SEVERITY_RANK: dict[str, int] = {
    "info": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}

# severity_gate=X means "block any finding with severity >= X".
# A `none` gate maps to a sentinel above the highest rank to disable the check.
_GATE_THRESHOLD: dict[str, int] = {
    "critical": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
    "none": 5,
}


def evaluate_policy(policy: Policy, report: AnalysisReport) -> tuple[Violation, ...]:
    """Return every ``Violation`` triggered by ``policy`` against ``report``.

    The five checks run independently and their violations concatenate;
    callers do not get an early-exit semantics so the brand-voice error
    block can list every reason at once.

    Args:
        policy: The loaded org governance policy.
        report: The completed analysis report.

    Returns:
        Tuple of ``Violation`` (empty when the run passes).
    """
    out: list[Violation] = []
    out.extend(_check_severity_gate(policy, report.findings))
    out.extend(_check_forbidden_rule_ids(policy, report.findings))
    out.extend(_check_forbidden_ai_lint(policy, report.ai_lint))
    out.extend(_check_min_score(policy, report))
    out.extend(_check_required_dimensions(policy, report))
    return tuple(out)


def _check_severity_gate(
    policy: Policy,
    findings: tuple[Finding, ...],
) -> list[Violation]:
    """Block findings whose severity rank meets or exceeds the gate threshold."""
    threshold = _GATE_THRESHOLD[policy.severity_gate]
    if threshold > 4:  # 'none' disables the gate
        return []
    out: list[Violation] = []
    for f in findings:
        rank = SEVERITY_RANK.get(f.severity, 0)
        if rank >= threshold:
            out.append(
                Violation(
                    kind="severity_gate",
                    message=(f"{f.severity} finding {f.id} exceeds gate {policy.severity_gate!r}"),
                    finding_id=f.id,
                )
            )
    return out


def _check_forbidden_rule_ids(
    policy: Policy,
    findings: tuple[Finding, ...],
) -> list[Violation]:
    """Block any finding whose ``rule_id`` appears in the forbidden tuple."""
    if not policy.forbidden_rule_ids:
        return []
    forbidden = set(policy.forbidden_rule_ids)
    return [
        Violation(
            kind="forbidden_rule_id",
            message=f"forbidden rule {f.rule_id} present in finding {f.id}",
            finding_id=f.id,
            rule_id=f.rule_id,
        )
        for f in findings
        if f.rule_id and f.rule_id in forbidden
    ]


def _check_forbidden_ai_lint(policy: Policy, scan: AgentScanReport | None) -> list[Violation]:
    """Block forbidden ai-lint rules, which live outside ``report.findings``.

    A scan that did not run, or could not read a file, fails too: nobody
    checked the rule the policy names there.
    """
    forbidden = {rule.rule_id for rule in ALL_RULES} & set(policy.forbidden_rule_ids)
    if not forbidden:
        return []
    if scan is None:
        return [Violation(kind="forbidden_rule_id", message="ai-lint did not run, so forbidden rules are unchecked")]
    blocking = forbidden | {UNREADABLE.rule_id}
    return [_ai_lint_violation(f) for f in scan.findings if f.rule_id in blocking]


def _ai_lint_violation(finding: AgentScanFinding) -> Violation:
    """Say which rule was broken, or that the file could not be checked."""
    place = f"{finding.file_path}:{finding.line}"
    message = f"forbidden rule {finding.rule_id} present in {place}"
    if finding.rule_id == UNREADABLE.rule_id:
        message = f"ai-lint could not check {finding.file_path}, so forbidden rules are unchecked there"
    return Violation(kind="forbidden_rule_id", message=message, rule_id=finding.rule_id)


def _check_min_score(policy: Policy, report: AnalysisReport) -> list[Violation]:
    """Block when ``score_card.overall_score`` falls below the floor."""
    floor = policy.min_score_overall
    if floor is None:
        return []
    actual = report.score_card.overall_score
    if actual >= floor:
        return []
    return [
        Violation(
            kind="min_score_overall",
            message=f"overall score {actual:.1f} below required {floor:.1f}",
        )
    ]


def _check_required_dimensions(
    policy: Policy,
    report: AnalysisReport,
) -> list[Violation]:
    """Block when a required dimension is absent from ``score_card.dimensions``."""
    if not policy.required_dimensions:
        return []
    present = {d.dimension for d in report.score_card.dimensions}
    return [
        Violation(
            kind="required_dimension",
            message=f"required dimension {required!r} missing from report",
            dimension=required,
        )
        for required in policy.required_dimensions
        if required not in present
    ]


__all__ = ["SEVERITY_RANK", "evaluate_policy"]
