"""Known-vulnerability check for a scanned repository's dependencies (Layer 2).

``build_inventory`` reads lockfiles and decides what may be looked up;
``audit_dependencies`` asks a :class:`VulnerabilityFeedPort` and builds the
report section. The result never touches ``findings`` or the score card.

Only the paths given are read. The caller passes the pre-flight-filtered file
tree, so a file excluded by ``.gitignore`` or ``.spectraignore`` never leaves
the machine through this route either.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase

from spectra.entities.dependency_audit import (
    DependencyAuditReport,
    DependencyAuditStatus,
    DependencyFinding,
    DependencyInventory,
    FeedResult,
    PackageEcosystem,
    PackageRef,
    UncheckedDependency,
)
from spectra.use_cases.ai_lint_text import sanitize_untrusted
from spectra.use_cases.interfaces import VulnerabilityFeedPort
from spectra.use_cases.lockfile_parsing import (
    UNSUPPORTED_LOCKFILES,
    ParsedFile,
    declared_npm,
    declared_python,
    normalize_name,
    parser_for,
    private_npm_scopes,
)

FileReader = Callable[[str], str]

_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4, None: 5}
_MANIFESTS: dict[str, tuple[PackageEcosystem, Callable[[str], tuple[str, ...]]]] = {
    "pyproject.toml": ("PyPI", declared_python),
    "package.json": ("npm", declared_npm),
}
_PARSE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError)


class _InventoryBuilder:
    """Collects packages across files; one bad file never hides the others."""

    def __init__(self, reader: FileReader) -> None:
        self._reader = reader
        self.packages: list[PackageRef] = []
        self.unchecked: list[UncheckedDependency] = []
        self.unread: list[str] = []
        self.files_read: list[str] = []
        self.private_npm: list[str] = []

    def read_npmrc(self, path: str) -> None:
        """Learn which npm names the repo routes to a private registry."""
        try:
            self.private_npm.extend(private_npm_scopes(self._reader(path)))
        except _PARSE_ERRORS as exc:
            # Unknown registry config: assume every npm package is private.
            self.private_npm.append("*")
            self._note(path, exc)

    def read_lockfile(self, path: str) -> None:
        """Parse one lockfile into packages and unchecked entries."""
        parser = parser_for(path)
        if parser is None:
            return
        try:
            parsed = parser(path, self._reader(path))
        except _PARSE_ERRORS as exc:
            self._note(path, exc)
            return
        self._merge(parsed)

    def read_manifest(self, path: str) -> None:
        """Report declared dependencies that no lockfile resolved."""
        ecosystem, declared = _MANIFESTS[_basename(path)]
        try:
            names = declared(self._reader(path))
        except _PARSE_ERRORS as exc:
            self._note(path, exc)
            return
        self.files_read.append(path)
        known = {p.name for p in self.packages if p.ecosystem == ecosystem} | {u.name for u in self.unchecked}
        missing = sorted({normalize_name(ecosystem, name) for name in names} - known)
        self.unchecked.extend(
            UncheckedDependency(name=sanitize_untrusted(name), file_path=path, reason="no-exact-version")
            for name in missing
        )

    def _merge(self, parsed: ParsedFile) -> None:
        self.files_read.append(parsed.path)
        self.packages.extend(parsed.packages)
        self.unchecked.extend(parsed.unchecked)
        if parsed.problem:
            self.unread.append(f"{sanitize_untrusted(parsed.path)}: {parsed.problem}")

    def _note(self, path: str, exc: BaseException) -> None:
        self.unread.append(f"{sanitize_untrusted(path)}: could not be read ({sanitize_untrusted(str(exc), 80)})")


def build_inventory(
    file_paths: Iterable[str], reader: FileReader, exclude: tuple[str, ...] = ()
) -> DependencyInventory:
    """Read every supported dependency file and split packages into checkable and not.

    Args:
        file_paths: Repository-relative paths, already filtered by pre-flight.
        reader: Returns the text of one path; may raise ``OSError``/``ValueError``.
        exclude: Package-name globs that must never be sent to a feed.
    """
    paths = sorted(p for p in file_paths if "node_modules" not in p.split("/"))
    builder = _InventoryBuilder(reader)
    for path in (p for p in paths if _basename(p) == ".npmrc"):
        builder.read_npmrc(path)
    for path in paths:
        builder.read_lockfile(path)
    for path in (p for p in paths if _basename(p) in _MANIFESTS):
        builder.read_manifest(path)
    builder.unread.extend(
        f"{sanitize_untrusted(p)}: format not supported yet" for p in paths if _basename(p) in UNSUPPORTED_LOCKFILES
    )
    return _apply_exclusions(builder, exclude)


def _basename(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _apply_exclusions(builder: _InventoryBuilder, exclude: tuple[str, ...]) -> DependencyInventory:
    kept: list[PackageRef] = []
    unchecked = list(builder.unchecked)
    for ref in builder.packages:
        if _matches(ref.name, exclude):
            unchecked.append(UncheckedDependency(name=ref.name, file_path=ref.file_path, reason="excluded"))
        elif ref.ecosystem == "npm" and _matches(ref.name, tuple(builder.private_npm)):
            unchecked.append(
                UncheckedDependency(name=ref.name, file_path=ref.file_path, reason="not-from-public-registry")
            )
        else:
            kept.append(ref)
    return DependencyInventory(
        packages=tuple(dict.fromkeys(kept)),
        unchecked=tuple(dict.fromkeys(unchecked)),
        unread_files=tuple(builder.unread),
        files_read=tuple(builder.files_read),
    )


def _matches(name: str, globs: tuple[str, ...]) -> bool:
    return any(fnmatchcase(name.lower(), glob.lower()) for glob in globs)


async def audit_dependencies(inventory: DependencyInventory, feed: VulnerabilityFeedPort) -> DependencyAuditReport:
    """Look up ``inventory.packages`` and return the unscored report section."""
    result = await feed.lookup(inventory.packages) if inventory.packages else FeedResult()
    unanswered = tuple(
        UncheckedDependency(name=p.name, file_path=p.file_path, reason="feed-unavailable") for p in result.unanswered
    )
    return DependencyAuditReport(
        status=_status(inventory, result),
        feed=feed.host,
        findings=tuple(sorted(result.findings, key=_finding_order)),
        packages_checked=_distinct(inventory.packages) - _distinct(result.unanswered),
        unchecked=(*inventory.unchecked, *unanswered),
        unread_files=inventory.unread_files,
        files_read=inventory.files_read,
        error_code=result.error.code if result.error else None,
    )


def _status(inventory: DependencyInventory, result: FeedResult) -> DependencyAuditStatus:
    if inventory.packages and len(result.unanswered) == len(inventory.packages):
        return "failed"
    if result.error or result.unanswered or inventory.unchecked or inventory.unread_files:
        return "partial"
    return "complete"


def _distinct(packages: tuple[PackageRef, ...]) -> int:
    """Count package versions once, even when several lockfiles list them."""
    return len({(p.ecosystem, p.name, p.version) for p in packages})


def _finding_order(finding: DependencyFinding) -> tuple[bool, int, str, str]:
    advisory = finding.advisory
    return (not advisory.is_malicious, _SEVERITY_ORDER[advisory.severity], finding.package.name, advisory.id)


__all__ = ["FileReader", "audit_dependencies", "build_inventory"]
