"""Turns raw OSV records into :class:`Advisory` objects (Layer 4, pure).

Record format: https://ossf.github.io/osv-schema/. Every string shown to a
user is sanitised here, because advisory text is third-party content.
"""

from __future__ import annotations

import re
from typing import Final

from spectra.entities.dependency_audit import Advisory, PackageRef
from spectra.entities.enums import Severity
from spectra.use_cases.ai_lint_text import sanitize_untrusted
from spectra.use_cases.lockfile_parsing import normalize_name

_SEVERITIES: Final[dict[str, Severity]] = {
    "CRITICAL": "critical",
    "HIGH": "high",
    "MODERATE": "medium",
    "MEDIUM": "medium",
    "LOW": "low",
}
_RANK: Final[dict[Severity | None, int]] = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0, None: -1}
_MAX_FIXED_SHOWN = 5
_RELEASE: Final = re.compile(r"v?(\d+(?:\.\d+)*)")


def advisories_for(package: PackageRef, records: list[dict[str, object]]) -> tuple[Advisory, ...]:
    """Convert records that match ``package``, merging aliases of one issue.

    PyPI and Go issues usually come back twice (``PYSEC-``/``GO-`` and
    ``GHSA-``). They are one problem, so they become one advisory.
    """
    groups: list[list[Advisory]] = []
    for record in records:
        if record.get("withdrawn"):
            continue
        advisory = _to_advisory(package, record)
        linked = [group for group in groups if any(_same_issue(advisory, other) for other in group)]
        groups = [group for group in groups if group not in linked]
        groups.append([advisory, *(item for group in linked for item in group)])
    return tuple(_merge(group) for group in groups)


def _to_advisory(package: PackageRef, record: dict[str, object]) -> Advisory:
    advisory_id = str(record.get("id", ""))
    is_malicious = advisory_id.startswith("MAL-")
    return Advisory(
        id=advisory_id,
        aliases=tuple(sanitize_untrusted(alias, 64) for alias in _strings(record.get("aliases"))),
        summary=sanitize_untrusted(str(record.get("summary") or "")),
        severity="critical" if is_malicious else _severity(record),
        fixed_versions=_fixed_versions(package, record),
        is_malicious=is_malicious,
    )


def _severity(record: dict[str, object]) -> Severity | None:
    """Return the database's own rating. A bare CVSS vector is left unrated."""
    specific = record.get("database_specific")
    label = specific.get("severity") if isinstance(specific, dict) else None
    return _SEVERITIES.get(label.upper()) if isinstance(label, str) else None


def _fixed_versions(package: PackageRef, record: dict[str, object]) -> tuple[str, ...]:
    fixed: list[str] = []
    for affected in _dicts(record.get("affected")):
        named = affected.get("package")
        if not isinstance(named, dict) or named.get("ecosystem") != package.ecosystem:
            continue
        if normalize_name(package.ecosystem, str(named.get("name"))) != package.name:
            continue
        ranges = [r for r in _dicts(affected.get("ranges")) if r.get("type") != "GIT"]
        events = [event for r in ranges for event in _dicts(r.get("events"))]
        fixed.extend(sanitize_untrusted(str(event["fixed"]), 64) for event in events if "fixed" in event)
    upgrades = [version for version in fixed if not _is_older(version, package.version)]
    return tuple(dict.fromkeys(upgrades))[:_MAX_FIXED_SHOWN]


def _is_older(candidate: str, locked: str) -> bool:
    """True for a fix on an older release line, which would be a downgrade.

    Compares release numbers only. Anything unclear counts as not older, so
    a real fix is never hidden.
    """
    left, right = _release(candidate), _release(locked)
    return left is not None and right is not None and left < right


def _release(version: str) -> tuple[int, ...] | None:
    match = _RELEASE.match(version)
    if match is None or "!" in version:
        return None
    parts = [int(part) for part in match.group(1).split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _same_issue(left: Advisory, right: Advisory) -> bool:
    return not {left.id, *left.aliases}.isdisjoint({right.id, *right.aliases})


def _merge(group: list[Advisory]) -> Advisory:
    """Keep the best-rated record and fold the others in as aliases."""
    best = max(group, key=lambda a: (a.is_malicious, _RANK[a.severity], a.id.startswith("GHSA-"), a.id))
    ids = {name for advisory in group for name in (advisory.id, *advisory.aliases)}
    fixed = best.fixed_versions or next((a.fixed_versions for a in group if a.fixed_versions), ())
    summary = best.summary or next((a.summary for a in group if a.summary), "")
    return best.model_copy(
        update={"aliases": tuple(sorted(ids - {best.id})), "fixed_versions": fixed, "summary": summary}
    )


def _dicts(value: object) -> list[dict[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


__all__ = ["advisories_for"]
