"""Entities for ``spectra analyze --check-deps`` — known-vulnerability matching.

Layer 1. Frozen value objects only; no imports beyond sibling entities.

The rule these types exist to protect: a dependency that was not checked is
never reported as clean. Anything skipped lands in ``unchecked`` or
``unread_files`` and makes the report ``partial``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from spectra.entities.enums import Severity
from spectra.entities.errors import SpectraError

PackageEcosystem = Literal["PyPI", "npm", "Go"]
"""Ecosystem names exactly as OSV spells them."""

UncheckedReason = Literal["no-exact-version", "not-from-public-registry", "excluded", "feed-unavailable"]
"""Why a dependency was not looked up."""

DependencyAuditStatus = Literal["complete", "partial", "failed"]


class PackageRef(BaseModel, frozen=True):
    """One package at one exact version, as recorded in a lockfile."""

    ecosystem: PackageEcosystem
    name: str
    version: str
    file_path: str


class UncheckedDependency(BaseModel, frozen=True):
    """A dependency that was found but not looked up."""

    name: str
    file_path: str
    reason: UncheckedReason


class DependencyInventory(BaseModel, frozen=True):
    """What the lockfiles and manifests of a repository say.

    Attributes:
        packages: Exact versions from a public registry; the only data that
            may be sent to an advisory feed.
        unchecked: Dependencies that will not be looked up, with the reason.
        unread_files: ``"path: reason"`` for dependency files that could not
            be used.
        files_read: Paths that were parsed.
    """

    packages: tuple[PackageRef, ...] = ()
    unchecked: tuple[UncheckedDependency, ...] = ()
    unread_files: tuple[str, ...] = ()
    files_read: tuple[str, ...] = ()


class Advisory(BaseModel, frozen=True):
    """One published advisory. Text fields are already sanitised for display.

    ``severity`` is ``None`` when the feed gives no rating; it is never guessed.
    """

    id: str
    aliases: tuple[str, ...] = ()
    summary: str = ""
    severity: Severity | None = None
    fixed_versions: tuple[str, ...] = ()
    is_malicious: bool = False


class DependencyFinding(BaseModel, frozen=True):
    """A locked package version that a published advisory covers."""

    package: PackageRef
    advisory: Advisory


@dataclass(frozen=True)
class FeedResult:
    """Outcome of one feed lookup (Result pattern: feeds never raise).

    Attributes:
        findings: Matches for the packages that were answered.
        unanswered: Packages the feed gave no complete answer for.
        error: SPEC-015 when any request failed, else ``None``.
    """

    findings: tuple[DependencyFinding, ...] = ()
    unanswered: tuple[PackageRef, ...] = ()
    error: SpectraError | None = None


class DependencyAuditReport(BaseModel, frozen=True):
    """The unscored dependency section of an analysis report.

    ``status`` is ``complete`` only when every dependency found was looked up.
    """

    status: DependencyAuditStatus
    feed: str
    findings: tuple[DependencyFinding, ...] = ()
    packages_checked: int = 0
    unchecked: tuple[UncheckedDependency, ...] = ()
    unread_files: tuple[str, ...] = ()
    files_read: tuple[str, ...] = ()
    error_code: str | None = None


__all__ = [
    "Advisory",
    "DependencyAuditReport",
    "DependencyAuditStatus",
    "DependencyFinding",
    "DependencyInventory",
    "FeedResult",
    "PackageEcosystem",
    "PackageRef",
    "UncheckedDependency",
    "UncheckedReason",
]
