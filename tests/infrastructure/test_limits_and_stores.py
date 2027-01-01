"""Request limits, database upgrades and answers that no file could hold."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anthropic
import httpx
import pytest

from spectra.entities.errors import ERRORS, SpectraRetryError
from spectra.infrastructure import main, redis_rate_adapter
from spectra.infrastructure.agents.base_agent import _load_object, data_tags
from spectra.infrastructure.anthropic_adapter import translated_errors
from spectra.infrastructure.git_adapter import GitAdapter
from spectra.infrastructure.history import sqlite_report_store
from spectra.infrastructure.history.sqlite_repo_registry import SqliteRepoRegistry
from spectra.infrastructure.history.sqlite_report_store import _statements, apply_migrations
from spectra.infrastructure.inmemory_rate_adapter import InMemoryRateAdapter
from spectra.infrastructure.redis_rate_adapter import RedisRateAdapter
from spectra.infrastructure.retry_decorator import RetryDecorator, RetryPolicy
from spectra.use_cases.agent_deadline import deadline_paused, run_within


class _Redis:
    """Answers every script call with the same reply."""

    def __init__(self, reply: list[int]) -> None:
        self.reply = reply
        self.calls: list[tuple[object, ...]] = []

    async def eval(self, *args: object) -> list[int]:
        self.calls.append(args)
        return self.reply


def _adapter(client: object, fallback: AsyncMock | None = None) -> RedisRateAdapter:
    return RedisRateAdapter(client=client, rate_per_minute=60, bucket_key="b", fallback=fallback or AsyncMock())


class TestRedisLimit:
    async def test_damaged_bucket_cannot_hold_the_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pauses: list[float] = []
        clock = [0.0]

        async def _sleep(seconds: float) -> None:
            pauses.append(seconds)
            clock[0] += seconds + 5.0  # Redis and the event loop take time too

        monkeypatch.setattr(redis_rate_adapter.asyncio, "sleep", _sleep)
        monkeypatch.setattr(redis_rate_adapter, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
        adapter = _adapter(_Redis([0, 999_999_999]), fallback := AsyncMock())
        await adapter.acquire()
        assert max(pauses) <= 2.0
        assert clock[0] < 610
        fallback.acquire.assert_awaited_once_with(1)

    async def test_time_comes_from_the_server(self) -> None:
        client = _Redis([1, 0])
        await _adapter(client).acquire()
        script, _, *args = client.calls[0]
        assert "redis.call('TIME')" in str(script)
        assert args == ["b", "1", "1.000000", "1"]

    async def test_server_without_scripts_is_not_emulated(self) -> None:
        client = AsyncMock()
        client.eval.side_effect = RuntimeError("unknown command `eval`")
        adapter = _adapter(client, fallback := AsyncMock())
        await adapter.acquire()
        client.hmget.assert_not_awaited()
        fallback.acquire.assert_awaited_once()

    @pytest.mark.parametrize("url", ["redis://h", "rediss://h:6380/0", "unix:///tmp/redis.sock"])
    def test_every_redis_address_is_shared(self, url: str) -> None:
        assert isinstance(main._build_rate_coordinator(60, url), RedisRateAdapter)

    def test_unknown_address_is_named_as_such(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING):
            built = main._build_rate_coordinator(60, "https://user:pw@h")
        assert isinstance(built, InMemoryRateAdapter)
        assert "not recognised" in caplog.text
        assert "pw" not in caplog.text


async def test_each_retry_takes_a_token() -> None:
    gateway, coordinator = AsyncMock(), AsyncMock()
    gateway.analyze.side_effect = [SpectraRetryError(ERRORS["SPEC-002"])] * 2 + ["ok"]
    retry = RetryDecorator(gateway, RetryPolicy(backoff_base=0.0), rate_coordinator=coordinator)
    assert await retry.analyze("s", "u", "m", 1) == "ok"
    assert coordinator.acquire.await_count == 2


async def test_waiting_for_a_token_does_not_use_up_the_time_limit() -> None:
    gateway, coordinator = AsyncMock(), AsyncMock()
    gateway.analyze.side_effect = [SpectraRetryError(ERRORS["SPEC-002"]), "ok"]

    async def _wait(_tokens: int) -> None:
        await asyncio.sleep(0.3)

    coordinator.acquire.side_effect = _wait
    retry = RetryDecorator(gateway, RetryPolicy(backoff_base=0.0), rate_coordinator=coordinator)
    assert await run_within(0.15, retry.analyze("s", "u", "m", 1)) == "ok"


async def test_the_time_limit_goes_on_after_the_wait() -> None:
    async def work() -> None:
        async with deadline_paused():
            await asyncio.sleep(0)
        await asyncio.sleep(5)

    with pytest.raises(TimeoutError):
        await run_within(0.05, work())


def test_sdk_errors_are_translated() -> None:
    request = httpx.Request("POST", "https://api.anthropic.com")
    broken = anthropic.InternalServerError("x", response=httpx.Response(529, request=request), body=None)
    with pytest.raises(SpectraRetryError), translated_errors():
        raise broken
    denied = anthropic.AuthenticationError("x", response=httpx.Response(401, request=request), body=None)
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"), translated_errors():
        raise denied


class TestDatabases:
    def test_failed_upgrade_leaves_nothing_behind(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        script = tmp_path / "001.sql"
        script.write_text("CREATE TABLE a (x TEXT);\nCREATE TABLE broken (;\n")
        monkeypatch.setattr(sqlite_report_store, "list_migrations", lambda: (("001", script),))
        db = tmp_path / "history.db"
        with pytest.raises(sqlite3.Error):
            apply_migrations(db)
        with sqlite3.connect(db) as conn:
            tables = conn.execute("SELECT name FROM sqlite_master").fetchall()
        conn.close()
        assert tables == []

    def test_script_is_split_at_statements_not_at_semicolons(self) -> None:
        script = "-- a; b\nCREATE TABLE a (\n  x TEXT DEFAULT ';'\n);\nCREATE TABLE b (y);\n"
        assert len(list(_statements(script))) == 2

    def test_concurrent_adds_keep_every_tag(self, tmp_path: Path) -> None:
        db = tmp_path / "cache.db"
        stores = [SqliteRepoRegistry(db) for _ in range(6)]
        threads = [
            threading.Thread(target=store.add, args=("https://h/r",), kwargs={"tags": (f"t{i}",)})
            for i, store in enumerate(stores)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        (entry,) = stores[0].list()
        for store in stores:
            store.close()
        assert set(entry.tags) == {f"t{i}" for i in range(6)}


class TestAnswers:
    def test_half_a_character_becomes_a_question_mark(self) -> None:
        assert _load_object('{"title": "x\\ud83d"}') == {"title": "x?"}

    def test_a_list_is_not_an_object(self) -> None:
        assert _load_object("[1]") is None

    def test_tags_differ_every_time(self) -> None:
        assert data_tags("x") != data_tags("x")


def test_portfolio_reports_do_not_share_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    paths: list[str] = []
    monkeypatch.setattr(main, "_run_analysis", lambda **kwargs: paths.append(kwargs["output_path"]))
    for owner in ("a", "b"):
        main._portfolio_analyzer(f"https://github.com/{owner}/api")
    assert len(set(paths)) == 2


def test_alert_link_is_the_run_page(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (("SERVER_URL", "https://github.com"), ("REPOSITORY", "o/r"), ("RUN_ID", "12")):
        monkeypatch.setenv(f"GITHUB_{name}", value)
    assert main._run_page_url() == "https://github.com/o/r/actions/runs/12"
    monkeypatch.delenv("GITHUB_RUN_ID")
    assert main._run_page_url() is None


async def test_file_name_that_is_not_text_is_left_out(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "ok.py").write_text("x")
    try:
        Path(os.fsdecode(bytes(tmp_path) + b"/bad\xff.py")).write_text("x")
    except OSError:
        pytest.skip("this file system only takes UTF-8 names")
    assert await GitAdapter().get_file_tree(str(tmp_path)) == ["ok.py"]
    assert "not UTF-8" in caplog.text
