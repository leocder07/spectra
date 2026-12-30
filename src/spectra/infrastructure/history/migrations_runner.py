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


def identity_updates(repo_urls: Iterable[str]) -> tuple[tuple[str, str], ...]:
    """Return the ``(repo_signature, repo_url)`` updates for ``IDENTITY_MIGRATION``.

    Skips a relative path such as ``.``: the row does not say which
    directory it meant, so the scan cannot be matched to a repo any more.
    """
    return tuple((repo_identity(url), url) for url in repo_urls if not is_relative_source(url))
