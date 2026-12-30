"""Waiver-based finding filter (#18) + inline-pragma scanner (#68 partial).

Pure functions only — no I/O, no infrastructure imports. Suppression is
keyed by ``compute_finding_signature(file_path, rule_id, severity)`` so
findings stay waivable across cosmetic id changes.

Inline pragma format::

    # spectra: ignore-next-line RULE-ID

The pragma applies to the immediately following line (line N+1 if the
pragma is on line N). One-shot, never persisted to disk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from spectra.entities.models import INJECTION_RULE_ID, Waiver, compute_finding_signature

if TYPE_CHECKING:
    from spectra.entities.models import Finding


_INLINE_PRAGMA_RE = re.compile(r"(?:#|//)\s*spectra:\s*ignore-next-line\s+([A-Za-z0-9_\-]+)")


@dataclass(frozen=True)
class InlinePragma:
    """One ``# spectra: ignore-next-line RULE`` directive in source.

    Attributes:
        file_path: Repo-relative path of the file containing the pragma.
        line: 1-based line number of the finding the pragma suppresses
            (i.e. the line AFTER the pragma comment).
        rule_id: The rule_id this pragma waives.
    """

    file_path: str
    line: int
    rule_id: str


def filter_findings_by_waivers(
    findings: tuple[Finding, ...],
    waivers: tuple[Waiver, ...],
) -> tuple[Finding, ...]:
    """Drop findings whose composite signature matches any waiver.

    Signature = ``compute_finding_signature(file_path, rule_id, severity)``.

    Args:
        findings: Validated, deduplicated findings from the pipeline.
        waivers: Verified, non-expired waivers (signature already checked
            by the loader). Both empty tuples are valid.

    Returns:
        Findings that survived the suppression pass — input order preserved.
    """
    if not waivers:
        return findings
    suppressed = {w.finding_signature for w in waivers}
    return tuple(
        f for f in findings if compute_finding_signature(f.location.file_path, f.rule_id, f.severity) not in suppressed
    )


def parse_inline_pragmas(file_path: str, source: str) -> tuple[InlinePragma, ...]:
    """Scan ``source`` for ``# spectra: ignore-next-line RULE`` directives.

    The matched pragma's ``line`` is the line the directive AFFECTS — the
    line immediately following the comment. A pragma at EOF (no line to
    suppress) is dropped silently.

    Args:
        file_path: Repo-relative path; recorded on each emitted pragma.
        source: Raw file text.

    Returns:
        Tuple of pragmas in source-order.
    """
    out: list[InlinePragma] = []
    lines = source.splitlines()
    for idx, line in enumerate(lines, start=1):
        match = _INLINE_PRAGMA_RE.search(line)
        if match is None:
            continue
        target_line = idx + 1
        if target_line > len(lines):
            continue  # pragma at EOF
        out.append(InlinePragma(file_path=file_path, line=target_line, rule_id=match.group(1)))
    return tuple(out)


def drop_ignored_findings(
    findings: tuple[Finding, ...],
    pragmas: tuple[InlinePragma, ...],
    protected_rules: tuple[str, ...] = (),
) -> tuple[Finding, ...]:
    """Drop findings that an ignore comment names at their exact line.

    Two kinds never match, because a pull request can add the comment itself:
    a prompt-injection finding, and a rule the policy forbids. Only a signed
    waiver suppresses those.

    Args:
        findings: Findings to consider for suppression.
        pragmas: Parsed inline directives from ``parse_inline_pragmas``.
        protected_rules: ``forbidden_rule_ids`` of the active policy.

    Returns:
        Findings that survived, in input order.
    """
    protected = {INJECTION_RULE_ID, *protected_rules}
    ignored = {(p.file_path, p.line, p.rule_id) for p in pragmas if p.rule_id not in protected}
    return tuple(f for f in findings if (f.location.file_path, f.location.line_start, f.rule_id) not in ignored)


__all__ = [
    "InlinePragma",
    "drop_ignored_findings",
    "filter_findings_by_waivers",
    "parse_inline_pragmas",
]
