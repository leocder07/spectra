"""Regression tests for reports that looked complete when they were not."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import pytest

from spectra.entities.errors import ERRORS, AgentError
from spectra.entities.models import AgentOutput, CacheSecret, FileLocation, Finding
from spectra.infrastructure.cache_adapter import SqliteCacheAdapter
from spectra.infrastructure.redis_cache_adapter import RedisCacheAdapter
from spectra.infrastructure.tiered_cache_adapter import TieredCacheAdapter
from spectra.use_cases.analyze_repository import _keep_most_severe, _parse_critique_json
from tests.use_cases.test_cache_staleness import _Repo

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from spectra.entities.enums import Severity

_SECRET = CacheSecret(value=b"\x05" * 32)


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[SqliteCacheAdapter]:
    adapter = SqliteCacheAdapter(db_path=tmp_path / "cache.db")
    adapter.bind_run_context("bound-models", "prompts", "v1", "0.0.0")
    yield adapter
    adapter.close()


def _critique(raw: str) -> AsyncMock:
    agent = AsyncMock()
    agent.role = "critique"
    agent.run.return_value = AgentOutput(
        agent_role="critique", findings=(), tokens_used=1, duration_seconds=0.0, raw_response=raw
    )
    return agent


# ── The plan ─────────────────────────────────────────────────


async def test_specialist_without_a_focus_area_still_runs(cache: SqliteCacheAdapter) -> None:
    repo = _Repo(cache=cache, plan='{"focus_areas": [{"agent": "quality", "files": ["src/a.py"]}]}')
    await repo.scan()
    assert sorted(repo.calls) == sorted(
        ["meta_prompter", "architecture", "security", "quality", "documentation", "dependency", "performance"]
    )


async def test_each_focus_area_is_described_to_its_own_call(cache: SqliteCacheAdapter) -> None:
    plan = {
        "focus_areas": [
            {"agent": "security", "files": ["src/a.py"], "concerns": ["login"]},
            {"agent": "security", "files": ["src/b.py"], "concerns": ["billing"]},
        ]
    }
    repo = _Repo(cache=cache, plan=json.dumps(plan))
    ctx = repo.context()
    await repo.scan(ctx)
    security = next(s for s in ctx.specialists if s.role == "security")
    first, second = (call.args[0] for call in security.run.await_args_list)
    assert "Files: src/a.py" in first
    assert "Concerns: login" in first
    assert "billing" not in first
    assert "Files: src/b.py" in second
    assert "Concerns: billing" in second
    assert "login" not in second


# ── The critique ─────────────────────────────────────────────


async def test_critique_rejecting_one_finding_keeps_another_with_the_same_agent_id(
    cache: SqliteCacheAdapter,
) -> None:
    repo = _Repo(cache=cache)
    ctx = repo.context()
    security = next(s for s in ctx.specialists if s.role == "security")

    def _output(path: str) -> AgentOutput:
        finding = Finding(
            id="sec-000",
            dimension="security",
            severity="critical",
            title=path,
            description="d",
            location=FileLocation(file_path=path, line_start=1),
            recommendation="r",
            agent_role="security",
            confidence=0.9,
        )
        return AgentOutput(
            agent_role="security", findings=(finding,), tokens_used=1, duration_seconds=0.0, raw_response="{}"
        )

    security.run.side_effect = [_output("src/a.py"), _output("src/b.py")]
    critique = _critique('{"rejected_findings": [{"id": "sec-000"}]}')
    report = await repo.scan(replace(ctx, critique_agent=critique))
    assert [f.title for f in report.findings] == ["src/b.py"]
    assert report.validation_status == "validated"


@pytest.mark.parametrize("raw", [None, "not json"])
async def test_failed_critique_is_not_reported_as_validated_or_cached(
    cache: SqliteCacheAdapter, raw: str | None
) -> None:
    repo = _Repo(cache=cache)
    critique = _critique(raw or "{}")
    if raw is None:
        critique.run.side_effect = AgentError(ERRORS["SPEC-008"])
    report = await repo.scan(replace(repo.context(), critique_agent=critique))
    assert report.validation_status == "non-validated:critique-skipped"
    await repo.scan(replace(repo.context(), critique_agent=critique))
    assert critique.run.await_count == 2


# ── The cache ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "method", ["get_full_report", "put_full_report", "get_batch_findings", "put_batch_findings", "record_hit"]
)
async def test_cache_errors_do_not_stop_the_scan(cache: SqliteCacheAdapter, method: str) -> None:
    broken = MagicMock(wraps=cache)
    getattr(broken, method).side_effect = AgentError(ERRORS["SPEC-010"])
    repo = _Repo(cache=broken, security_paths=("src/a.py",))
    report = await repo.scan()
    assert [f.title for f in report.findings] == ["Issue in src/a.py"]


@pytest.mark.parametrize("quick", [True, False])
async def test_second_machine_reuses_the_remote_cache(tmp_path: Path, quick: bool) -> None:
    server = fakeredis.FakeServer()

    def _machine(name: str) -> TieredCacheAdapter:
        local = SqliteCacheAdapter(db_path=tmp_path / name, secret=_SECRET)
        client = fakeredis.aioredis.FakeRedis(server=server)
        tiered = TieredCacheAdapter(local=local, remote=RedisCacheAdapter(client=client, secret=_SECRET))
        tiered.bind_run_context("bound-models", "prompts", "v1", "0.0.0")
        return tiered

    first = _machine("one.db")
    repo = _Repo(cache=first, security_paths=("src/a.py",))
    original = await repo.scan(replace(repo.context(), cache_warmer=first))
    assert repo.calls
    await first.aclose()

    second = _machine("two.db")
    repo = _Repo(cache=second, security_paths=("src/a.py",))
    report = await repo.scan(replace(repo.context(quick=quick), cache_warmer=second))
    await second.aclose()
    assert report.findings == original.findings
    # --quick makes a different report key, so only the batches are reused there.
    assert "security" not in repo.calls
    assert bool(repo.calls) is quick


def test_most_severe_finding_on_a_line_survives() -> None:
    low = _on_line("low")
    critical = _on_line("critical")
    for order in ((low, critical), (critical, low)):
        assert [f.severity for f in _keep_most_severe([*order])] == ["critical"]


def test_another_rule_on_the_same_line_survives() -> None:
    forbidden = _on_line("low").model_copy(update={"rule_id": "insecure-transport"})
    worse = _on_line("critical").model_copy(update={"rule_id": "hardcoded-secret"})
    assert _keep_most_severe([forbidden, worse]) == (forbidden, worse)


def _on_line(severity: Severity) -> Finding:
    return Finding(
        id="sec-000",
        dimension="security",
        severity=severity,
        title="t",
        description="d",
        location=FileLocation(file_path="a.py", line_start=1),
        recommendation="r",
        agent_role="security",
        confidence=0.9,
    )


def test_critique_verdict_with_text_around_it_is_read() -> None:
    assert _parse_critique_json('Here you go:\n{"rejected_findings": []}\nDone') == {"rejected_findings": []}
    assert _parse_critique_json("no verdict") is None
