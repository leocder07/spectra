"""Shared migration loader for both history-store backends (#25, ADR-022 §4).

Migrations are raw SQL files in ``migrations/`` named ``NNN_<slug>.sql``.
They are applied in lexicographic order; each one runs in a transaction;
applied versions are tracked in ``schema_migrations`` so reruns skip them.

We deliberately reject Alembic — see ADR-022 §4 for the reasoning.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from spectra.use_cases.repo_identity import is_relative_source, repo_identity

if TYPE_CHECKING:
    from collections.abc import Iterable

MIGRATIONS_DIR: Path = Path(__file__).parent / "migrations"
"""Absolute path to the SQL migration files. Shared by both backends."""

_MIGRATIONS_GLOB = "*.sql"

IDENTITY_MIGRATION = "002_repo_identity"
"""Files old scans under ``repo_identity``. They were filed under a digest of
the file list. SQL cannot compute the value, so each backend runs it in Python."""

UTC_MIGRATION = "003_utc_timestamps"
"""Postgres only. Rewrites times that were stored in the server's own zone."""


def list_migrations() -> tuple[tuple[str, Path], ...]:
    """Return ``((version, path), ...)`` sorted by version.

    The version string is the filename without the ``.sql`` extension —
    e.g. ``001_initial_schema``. Lexicographic sort matches semantic
    order because every file starts with a zero-padded numeric prefix.
    """
    files = sorted(MIGRATIONS_DIR.glob(_MIGRATIONS_GLOB))
    return tuple((path.stem, path) for path in files)


def read_migration_sql(path: Path) -> str:
    """Read a migration file and return its SQL contents."""
    return path.read_text(encoding="utf-8")


def identity_updates(scans: Iterable[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """Turn ``(scan_id, repo_url)`` rows into ``(identity, identity, scan_id)``.

    The identity appears twice because each row holds it twice: in its own
    column and inside ``summary_json``. Skips a path such as ``.`` or
    ``~/repo``: the row does not say which directory or whose home it meant,
    so the scan cannot be matched to a repo any more.
    """
    updates = []
    for scan_id, repo_url in scans:
        if not is_relative_source(repo_url):
            identity = repo_identity(repo_url)
            updates.append((identity, identity, scan_id))
    return updates
