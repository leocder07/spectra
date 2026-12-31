"""What a chat alert says, and which findings deserve one.

Layer 2, pure functions. File names, titles and descriptions come from the
scanned repository or from a model that read it, so everything here goes
through :func:`alert_text` before it reaches a Slack or Teams channel.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from spectra.entities.models import NotifierMessage, alert_key
from spectra.use_cases.ai_lint_text import sanitize_untrusted

if TYPE_CHECKING:
    from spectra.entities.models import Finding, ReportSummary

_DESCRIPTION_LIMIT: Final[int] = 1000


def alert_text(value: str, limit: int = 160) -> str:
    """Return ``value`` on one line, without secrets, links or code marks."""
    return sanitize_untrusted(value, limit).replace("](", "] (").replace("`", "'")


def new_critical_findings(
    current: tuple[Finding, ...],
    previous: ReportSummary | None,
) -> tuple[Finding, ...]:
    """Return the critical and high findings that the previous scan did not have.

    All of them count as new on the first scan of a repository, and after a
    scan saved by a release that did not keep ``alert_keys``.
    """
    known = frozenset(previous.alert_keys or ()) if previous else frozenset()
    return tuple(f for f in current if f.severity in ("critical", "high") and alert_key(f) not in known)


def finding_message(finding: Finding, repo_name: str, link_url: str | None) -> NotifierMessage:
    """Build the alert for one finding."""
    title = alert_text(finding.title)
    where = f"{alert_text(finding.location.file_path)}:{finding.location.line_start}"
    body = f"**{title}** ({finding.severity})\n\n`{where}`: {alert_text(finding.description, _DESCRIPTION_LIMIT)}"
    if finding.recommendation:
        body += f"\n\n**Fix:** {alert_text(finding.recommendation, _DESCRIPTION_LIMIT)}"
    return NotifierMessage(
        title=f"Spectra: {alert_text(repo_name)}: {title}",
        body_markdown=body,
        severity=finding.severity,
        link_url=link_url,
    )


__all__ = ["alert_text", "finding_message", "new_critical_findings"]
