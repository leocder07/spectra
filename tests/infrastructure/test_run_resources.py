"""Tests that a run closes everything it opened, also when it fails early."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spectra.adapters.analyze_options import AnalyzeOptions
from spectra.entities.errors import AgentError
from spectra.infrastructure.main import _run_analysis
from spectra.infrastructure.run_resources import RunResources


class _Sync:
    def __init__(self, log: list[str], name: str) -> None:
        self._log, self._name = log, name

    def close(self) -> None:
        self._log.append(self._name)


class _Async(_Sync):
    async def aclose(self) -> None:
        self._log.append(f"{self._name} (async)")


async def test_closes_the_latest_first_and_prefers_aclose() -> None:
    log: list[str] = []
    async with RunResources() as resources:
        first = resources.own(_Sync(log, "first"))
        resources.own(_Async(log, "second"))
        assert resources.own(None) is None
        assert isinstance(first, _Sync)

    assert log == ["second (async)", "first"]


async def test_a_failed_close_does_not_stop_the_others(caplog: pytest.LogCaptureFixture) -> None:
    log: list[str] = []
    async with RunResources() as resources:
        resources.own(_Sync(log, "first"))
        resources.defer(AsyncMock(side_effect=OSError("redis://user:secret@host")))

    assert log == ["first"]
    assert "Cleanup step failed: OSError" in caplog.text


async def test_the_error_that_ended_the_run_is_the_one_raised() -> None:
    log: list[str] = []

    async def _run() -> None:
        async with RunResources() as resources:
            resources.own(_Sync(log, "first"))
            resources.defer(AsyncMock(side_effect=OSError))
            raise ValueError("the real problem")

    with pytest.raises(ValueError, match="the real problem"):
        await _run()

    assert log == ["first"]


async def test_a_cancelled_run_is_closed_too() -> None:
    log: list[str] = []

    async def _run() -> None:
        async with RunResources() as resources:
            resources.own(_Sync(log, "first"))
            await asyncio.sleep(60)

    task = asyncio.create_task(_run())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert log == ["first"]


class TestRunAnalysisCleanup:
    """``_run_analysis`` against a real local repo, with the outside world mocked."""

    @pytest.fixture
    def repo(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
        for name in ("HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            monkeypatch.setenv(name, str(tmp_path / name.lower()))
        root = tmp_path / "repo"
        (root / ".git").mkdir(parents=True)
        (root / "app.py").write_text("print('hi')\n")
        return root

    async def test_a_malformed_policy_leaves_nothing_open(self, repo: Path) -> None:
        (repo / ".spectra-policy.yml").write_text("no_such_setting: 1\n")
        store, tracker, cache, coordinator = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        for closable in (store, tracker, cache):
            del closable.aclose
        coordinator.aclose = AsyncMock()
        adapter = MagicMock(close=AsyncMock(side_effect=OSError))
        main = "spectra.infrastructure.main"
        with (
            patch(f"{main}.AnthropicAdapter", return_value=adapter),
            patch(f"{main}._provision_cache", return_value=cache),
            patch(f"{main}._build_rate_coordinator", return_value=coordinator),
            patch(f"{main}._provision_history_store_safe", return_value=store),
            patch(f"{main}._build_cost_tracker", return_value=tracker),
            pytest.raises(AgentError, match="SPEC-012"),
        ):
            await _run_analysis(AnalyzeOptions(str(repo), str(repo.parent / "out.html"), no_memory=True))

        for closable in (store, tracker, cache, adapter):
            closable.close.assert_called_once_with()
        coordinator.aclose.assert_awaited_once_with()

    async def test_a_failed_start_closes_the_model_client(self, repo: Path) -> None:
        adapter = MagicMock(close=AsyncMock())
        main = "spectra.infrastructure.main"
        with (
            patch(f"{main}.AnthropicAdapter", return_value=adapter),
            patch(f"{main}._provision_cache", side_effect=RuntimeError("cannot open")),
            pytest.raises(RuntimeError, match="cannot open"),
        ):
            await _run_analysis(AnalyzeOptions(str(repo), str(repo.parent / "out.html")))

        adapter.close.assert_awaited_once_with()
