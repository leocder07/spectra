"""Real-Postgres integration test for the history store (#25, ADR-022).

Skipped automatically unless ``SPECTRA_POSTGRES_URL`` is set.

To run locally::

    docker run --rm -d --name spectra-pg-test \\
        -e POSTGRES_USER=spectra -e POSTGRES_PASSWORD=spectra \\
        -e POSTGRES_DB=spectra_history -p 55432:5432 postgres:16
    SPECTRA_POSTGRES_URL=postgresql://spectra:spectra@localhost:55432/spectra_history \\
        pytest tests/integration/test_postgres_history_integration.py -m integration

In CI we add ``-m "not integration"`` by default so this is opt-in.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest

from spectra.entities.models import (
    DimensionScore,
    ReportSummary,
    ScoreCard,
    score_to_grade,
)
from spectra.infrastructure.history.migrations_runner import IDENTITY_MIGRATION, UTC_MIGRATION
from spectra.infrastructure.history.postgres_report_store import (
    PostgresReportStoreAdapter,
    apply_postgres_migrations,
    build_pool,
)
from spectra.use_cases.repo_identity import repo_identity

POSTGRES_URL = os.environ.get("SPECTRA_POSTGRES_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not POSTGRES_URL,
        reason="SPECTRA_POSTGRES_URL not set — Postgres integration test skipped",
    ),
]


def _scorecard() -> ScoreCard:
    dims = (
        DimensionScore(dimension="architecture", score=85.0, grade="B", findings_count=3, weight=0.25),
        DimensionScore(dimension="security", score=90.0, grade="A-", findings_count=2, weight=0.25),
        DimensionScore(dimension="quality", score=78.0, grade="C+", findings_count=5, weight=0.20),
        DimensionScore(dimension="documentation", score=70.0, grade="C-", findings_count=4, weight=0.10),
        DimensionScore(dimension="maintainability", score=82.0, grade="B", findings_count=3, weight=0.10),
        DimensionScore(dimension="performance", score=88.0, grade="B+", findings_count=1, weight=0.10),
    )
    overall = sum(d.score * d.weight for d in dims)
    return ScoreCard(
        overall_score=overall,
        overall_grade=score_to_grade(overall),
        dimensions=dims,
        total_findings=18,
    )


def _summary(repo_signature: str, *, scan_id: str | None = None, ts: datetime | None = None) -> ReportSummary:
    return ReportSummary(
        scan_id=scan_id or str(uuid.uuid4()),
        repo_signature=repo_signature,
        repo_url="https://github.com/octocat/spoon-knife",
        repo_name="spoon-knife",
        timestamp=ts or datetime.now(UTC),
        overall_score=82.5,
        overall_grade="B",
        score_card=_scorecard(),
        total_findings=18,
        finding_count_by_severity={"critical": 1, "high": 4, "medium": 8, "low": 3, "info": 2},
        finding_count_by_dimension={
            "architecture": 3,
            "security": 2,
            "quality": 5,
            "documentation": 4,
            "maintainability": 3,
            "performance": 1,
        },
        model_versions="claude-opus-4-7",
        prompt_versions="abcd1234",
        spectra_version="0.7.0",
        is_degraded=False,
        validation_status="validated",
        duration_seconds=142.7,
        cost_usd=0.42,
    )


@pytest.fixture
def pg_store() -> PostgresReportStoreAdapter:
    """Build a PostgresReportStoreAdapter against the live test DB."""
    pool = build_pool(POSTGRES_URL)
    apply_postgres_migrations(pool=pool)
    return PostgresReportStoreAdapter(pool=pool)


@pytest.mark.asyncio
async def test_postgres_round_trip_store_and_latest(pg_store: PostgresReportStoreAdapter) -> None:
    """The Postgres adapter satisfies the same contract as the SQLite adapter."""
    sig = uuid.uuid4().hex * 2  # 64-char unique signature per test run
    s = _summary(sig)

    await pg_store.store(s)
    latest = await pg_store.latest(sig)

    assert latest is not None
    assert latest.scan_id == s.scan_id


@pytest.mark.asyncio
async def test_postgres_history_window_query(pg_store: PostgresReportStoreAdapter) -> None:
    """Time-window queries return the right ordering and exclude out-of-range rows."""
    sig = uuid.uuid4().hex * 2
    older = _summary(sig, ts=datetime(2025, 1, 1, tzinfo=UTC))
    newer = _summary(sig, ts=datetime(2026, 4, 30, tzinfo=UTC))

    await pg_store.store(older)
    await pg_store.store(newer)

    result = await pg_store.history(
        sig,
        since=datetime(2026, 1, 1, tzinfo=UTC),
        until=datetime(2027, 1, 1, tzinfo=UTC),
    )

    assert len(result) == 1
    assert result[0].scan_id == newer.scan_id


@pytest.mark.asyncio
async def test_postgres_migration_refiles_old_scans(pg_store: PostgresReportStoreAdapter) -> None:
    """The migration moves a scan to its repo's key in the column and in the stored summary."""
    url = f"https://github.com/octocat/{uuid.uuid4().hex}"
    old = _summary(uuid.uuid4().hex).model_copy(update={"repo_url": url})
    await pg_store.store(old)
    with pg_store.pool.connection() as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = %s", (IDENTITY_MIGRATION,))

    assert apply_postgres_migrations(pool=pg_store.pool) == (IDENTITY_MIGRATION,)

    latest = await pg_store.latest(repo_identity(url))
    assert latest == old.model_copy(update={"repo_signature": repo_identity(url)})


def _stored_times(scan_id: str) -> tuple[datetime, datetime]:
    import psycopg

    with psycopg.connect(POSTGRES_URL) as conn:
        row = conn.execute("SELECT ts, created_at FROM reports WHERE scan_id = %s", (scan_id,)).fetchone()
    assert row is not None
    return row


@pytest.mark.asyncio
async def test_postgres_stores_utc_whatever_the_server_zone(pg_store: PostgresReportStoreAdapter) -> None:
    """The columns have no time zone, so the pool must override a server default."""
    from psycopg.conninfo import make_conninfo

    saved = _summary(uuid.uuid4().hex * 2, ts=datetime(2026, 4, 30, 12, tzinfo=UTC))
    pool = build_pool(make_conninfo(POSTGRES_URL, options="-c timezone=Asia/Kolkata"), min_size=1, max_size=1)
    try:
        await PostgresReportStoreAdapter(pool=pool).store(saved)
    finally:
        pool.close()

    assert _stored_times(saved.scan_id)[0] == datetime(2026, 4, 30, 12)  # noqa: DTZ001


@pytest.mark.asyncio
async def test_postgres_migration_moves_local_times_to_utc(pg_store: PostgresReportStoreAdapter) -> None:
    """A scan saved in the server's zone must not outrank a newer one saved in UTC."""
    sig = uuid.uuid4().hex * 2
    older = _summary(sig, ts=datetime(2026, 4, 30, 12, tzinfo=UTC))
    newer = _summary(sig, ts=datetime(2026, 4, 30, 12, 5, tzinfo=UTC))
    await pg_store.store(older)
    await pg_store.store(newer)
    before = [_stored_times(s.scan_id) for s in (older, newer)]
    with pg_store.pool.connection() as conn:
        shift = "UPDATE reports SET ts = ts + %s::interval, created_at = created_at + %s::interval WHERE scan_id = %s"
        conn.execute(shift, ("5:30", "5:30", older.scan_id))
        conn.execute("DELETE FROM schema_migrations WHERE version = %s", (UTC_MIGRATION,))

    assert apply_postgres_migrations(pool=pg_store.pool) == (UTC_MIGRATION,)

    assert [_stored_times(s.scan_id) for s in (older, newer)] == before
    assert await pg_store.latest(sig) == newer
