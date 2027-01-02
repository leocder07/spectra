"""Files Spectra keeps between runs: who can read them, and what survives a crash."""

from __future__ import annotations

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from importlib.util import find_spec
from pathlib import Path

import pytest

from spectra.entities.errors import AgentError
from spectra.entities.memory import MemoryEvent
from spectra.entities.models import AnalysisReport, DimensionScore, ScoreCard
from spectra.infrastructure import cache_adapter
from spectra.infrastructure.cache_adapter import SqliteCacheAdapter, shred_cache_file
from spectra.infrastructure.cost_tracker import SqliteCostTracker
from spectra.infrastructure.history.sqlite_repo_registry import SqliteRepoRegistry
from spectra.infrastructure.history.sqlite_report_store import SqliteReportStoreAdapter
from spectra.infrastructure.keyring_adapter import KeyringSecretAdapter
from spectra.infrastructure.local_file_memory_adapter import LocalFileMemoryAdapter
from spectra.infrastructure.private_file import prepare_private_file
from spectra.infrastructure.receipt_signer import InMemoryKeyStore, ReceiptSigner, verify_receipt
from spectra.use_cases.analyze_repository import _apply_critique
from tests.infrastructure.test_report_reading import _finding


def _open_memory(path: Path) -> None:
    LocalFileMemoryAdapter(path)._ensure_initialized()


_OPENERS = {
    "cache": SqliteCacheAdapter,
    "history": SqliteReportStoreAdapter,
    "portfolio": SqliteRepoRegistry,
    "cost log": lambda path: SqliteCostTracker(path, run_id="r"),
    "memory": _open_memory,
}


@pytest.fixture(params=_OPENERS.values(), ids=_OPENERS.keys())
def opener(request: pytest.FixtureRequest):
    """Open a store so it creates its file, then close it."""

    def _open(path: Path) -> None:
        store = request.param(path)
        if store is not None:
            store.close()

    return _open


def test_new_file_is_readable_by_its_owner_only(opener, tmp_path: Path) -> None:
    path = tmp_path / "new" / "data.db"

    opener(path)

    assert [p for p in path.parent.iterdir() if p.stat().st_mode & 0o077] == []
    assert path.parent.stat().st_mode & 0o077 == 0


def test_companions_of_an_older_database_are_closed_to_others(opener, tmp_path: Path) -> None:
    path = tmp_path / "data.db"
    opener(path)
    wal = tmp_path / "data.db-wal"
    wal.touch()
    for file in (path, wal):
        file.chmod(0o644)

    prepare_private_file(path)

    assert [p for p in tmp_path.iterdir() if p.stat().st_mode & 0o077] == []


def test_folder_where_anyone_can_swap_the_file_is_refused(tmp_path: Path) -> None:
    tmp_path.chmod(0o777)
    with pytest.raises(OSError, match="chmod o-w"):
        prepare_private_file(tmp_path / "data.db")
    assert list(tmp_path.iterdir()) == []

    for allowed in (0o1777, 0o775):
        tmp_path.chmod(allowed)
        prepare_private_file(tmp_path / "data.db")


def test_link_in_place_of_the_file_is_refused(opener, tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_text("keep")
    victim.chmod(0o644)
    path = tmp_path / "data.db"
    path.symlink_to(victim)

    with pytest.raises((AgentError, OSError)):
        opener(path)

    assert victim.read_text() == "keep"
    assert victim.stat().st_mode & 0o777 == 0o644


def test_shared_memory_folder_keeps_its_mode(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    _open_memory(tmp_path / "m.db")
    assert tmp_path.stat().st_mode & 0o777 == 0o755


def test_shred_removes_a_link_but_not_its_target(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_text("keep")
    link = tmp_path / "cache.db"
    link.symlink_to(victim)

    shred_cache_file(link)

    assert victim.read_text() == "keep"
    assert not link.is_symlink()


def test_cache_moved_aside_by_an_interrupted_run_is_put_back(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    with closing(SqliteRepoRegistry(path)) as registry:
        registry.add("https://example.com/r")
    path.replace(tmp_path / "cache.db.plain.bak")

    SqliteCacheAdapter(path).close()

    with closing(SqliteRepoRegistry(path)) as registry:
        assert [e.repo_url for e in registry.list()] == ["https://example.com/r"]
    assert not (tmp_path / "cache.db.plain.bak").exists()


def test_readable_copy_left_by_an_interrupted_run_is_deleted(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    SqliteCacheAdapter(path).close()
    backup = tmp_path / "cache.db.plain.bak"
    backup.write_text("old findings")

    SqliteCacheAdapter(path).close()

    assert not backup.exists()


def test_portfolio_is_kept_when_the_cache_is_encrypted(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    registry = SqliteRepoRegistry(path)
    registry.add("https://example.com/r", tags=("a",))
    registry.close()

    cache_adapter._keep_portfolio(path)

    with closing(SqliteRepoRegistry(tmp_path / "cache-plain.db")) as kept:
        entries = kept.list()
    assert [(e.repo_url, e.tags) for e in entries] == [("https://example.com/r", ("a",))]


class _RacingKeyring:
    """A keyring where another process stores its secret right after ours."""

    stored: str | None = None

    def get_password(self, service: str, account: str) -> str | None:
        return self.stored

    def set_password(self, service: str, account: str, password: str) -> None:
        self.stored = "ab" * 32


def test_first_run_uses_the_secret_the_keyring_kept() -> None:
    assert KeyringSecretAdapter(uid="1", backend=_RacingKeyring()).get().value == b"\xab" * 32


class _SlowKeyring:
    """A keyring that is slow enough for two first runs to overlap."""

    stored: str | None = None

    def get_password(self, service: str, account: str) -> str | None:
        found = self.stored
        time.sleep(0.05)
        return found

    def set_password(self, service: str, account: str, password: str) -> None:
        self.stored = password


@pytest.mark.skipif(find_spec("fcntl") is None, reason="no lock on Windows")
def test_simultaneous_first_runs_share_one_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    keyring = _SlowKeyring()

    def first_run(delay: float) -> bytes:
        time.sleep(delay)
        return KeyringSecretAdapter(uid="1", backend=keyring).get().value

    with ThreadPoolExecutor(4) as pool:
        secrets = set(pool.map(first_run, (0, 0.02, 0.04, 0.07)))

    assert {value.hex() for value in secrets} == {keyring.stored}


def test_a_failed_portfolio_copy_only_turns_the_cache_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "cache.db"
    SqliteCacheAdapter(path).close()

    def fail(_self: SqliteCacheAdapter) -> None:
        raise PermissionError("cache-plain.db")

    monkeypatch.setattr(SqliteCacheAdapter, "_select_encryption_status", lambda *_a, **_k: "sqlcipher")
    monkeypatch.setattr(SqliteCacheAdapter, "_migrate_plaintext_to_encrypted", fail)

    with pytest.raises(AgentError):
        SqliteCacheAdapter(path)


def _event(**fields: object) -> MemoryEvent:
    values = {"kind": "scan_completed", "repo_url": "r", "actor": "a", "occurred_at": datetime.now(UTC)}
    return MemoryEvent.model_validate(values | fields)


@pytest.mark.asyncio
async def test_memory_reads_a_time_without_a_zone_as_utc(tmp_path: Path) -> None:
    memory = LocalFileMemoryAdapter(tmp_path / "m.db")
    now = datetime.now(UTC)
    await memory.append_event(_event(id="old", occurred_at=now - timedelta(days=2)))
    await memory.append_event(_event(id="new", occurred_at=now))

    found = await memory.query_events(since=(now - timedelta(days=1)).replace(tzinfo=None))

    assert [e.id for e in found] == ["new"]
    assert await memory.query_events(limit=-1) == ()


@pytest.mark.asyncio
async def test_unreadable_memory_row_is_a_cache_error(tmp_path: Path) -> None:
    memory = LocalFileMemoryAdapter(tmp_path / "m.db")
    await memory.append_event(_event())
    with closing(sqlite3.connect(tmp_path / "m.db")) as conn, conn:
        conn.execute("UPDATE events SET payload_json = '{'")

    with pytest.raises(AgentError) as error:
        await memory.query_events()

    assert error.value.error.code == "SPEC-010"


def test_public_key_is_written_again_when_it_is_missing(tmp_path: Path) -> None:
    store = InMemoryKeyStore(tmp_path / "receipt.pub")
    dim = DimensionScore(dimension="security", score=90.0, grade="A", findings_count=0, weight=1.0)
    report = AnalysisReport(
        repo_url="https://example.com/r",
        repo_name="r",
        score_card=ScoreCard(overall_score=90.0, overall_grade="A", dimensions=(dim,), total_findings=0),
        findings=(),
        analysis_duration_seconds=1.0,
        total_tokens_used=1,
        total_cost_usd=0.1,
        agents_used=("security",),
    )
    ReceiptSigner(store).sign(report)
    store.public_key_path.unlink()
    store._pub_pem = None

    receipt = ReceiptSigner(store).sign(report)

    assert verify_receipt(receipt, store.public_key_path.read_bytes())


def test_finding_the_critique_confirmed_is_marked_validated() -> None:
    finding = _finding("d")
    critique = '{"validated_findings": [{"id": "F-1", "validated": true}], "rejected_findings": []}'

    assert _apply_critique((finding,), critique)[0].validated_by_critique
    assert not _apply_critique((finding,), critique.replace("F-1", "F-2"))[0].validated_by_critique


@pytest.mark.parametrize("value", ["null", "0", '"false"', "false"])
def test_only_a_clear_yes_confirms_a_finding(value: str) -> None:
    finding = _finding("text")
    entry = f'{{"id": "{finding.id}", "validated": {value}}}'
    critique = f'{{"validated_findings": [{entry}], "rejected_findings": []}}'
    assert not _apply_critique((finding,), critique)[0].validated_by_critique
