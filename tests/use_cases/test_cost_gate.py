"""The cost caps (SPEC-014), from the gate up to the whole pipeline."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from spectra.entities.enums import AgentRole
from spectra.entities.errors import ERRORS, AgentError, BudgetExceededError, SpectraRetryError
from spectra.entities.models import AgentOutput, AnalysisReport, AnalysisRequest, Codebase, RepoCacheKey, estimate_cost
from spectra.infrastructure.cache_adapter import SqliteCacheAdapter
from spectra.infrastructure.cost_tracker import InMemoryCostTracker, SqliteCostTracker
from spectra.use_cases.analyze_repository import PipelineContext, analyze_repository
from spectra.use_cases.cost_gate import CostGate, CostLimits, MeteredAgent
from spectra.use_cases.orchestrate_agents import run_specialists

_SPECIALISTS: tuple[AgentRole, ...] = (
    "architecture",
    "security",
    "quality",
    "documentation",
    "dependency",
    "performance",
)
_TOKENS_PER_USD = 1000 / 0.0088
_PLAN = json.dumps({"focus_areas": [{"agent": r, "files": ["src/a.py"]} for r in _SPECIALISTS]})


def _output(role: AgentRole, usd: float, raw: str = "{}") -> AgentOutput:
    return AgentOutput(
        agent_role=role,
        findings=(),
        tokens_used=round(usd * _TOKENS_PER_USD),
        duration_seconds=0.0,
        raw_response=raw,
    )


def _agent(role: AgentRole, usd: float = 0.0, *, raw: str = "{}", error: Exception | None = None) -> AsyncMock:
    agent = AsyncMock()
    agent.role = role
    agent.run.side_effect = error
    agent.run.return_value = _output(role, usd, raw)
    return agent


def _gate(per_run: float | None = None, per_hour: float | None = None) -> CostGate:
    return CostGate(InMemoryCostTracker(), CostLimits(per_run=per_run, per_hour=per_hour))


class TestCostGate:
    def test_projection_covers_the_prompt(self) -> None:
        gate = _gate(per_run=5.0)
        assert gate.project("security", "x" * 300_000) > estimate_cost((_output("security", 1.0),))

    def test_projection_uses_the_price_of_the_model_that_will_run(self) -> None:
        pinned = CostGate(InMemoryCostTracker(), CostLimits(per_run=5.0), {"security": "claude-opus-4-7"})
        default = _gate(per_run=5.0).project("security", "p" * 30_000)
        assert pinned.project("security", "p" * 30_000) == pytest.approx(default * 1.25, abs=0.001)
        assert pinned.project("quality", "p" * 30_000) == default

    def test_projection_follows_the_dearest_specialist_so_far(self) -> None:
        gate = _gate(per_run=5.0)
        gate.record("prompt", _output("architecture", 1.14))
        gate.record("prompt", _output("security", 0.90))
        assert gate.project("quality", "prompt") == pytest.approx(1.14, abs=0.01)

    def test_planner_and_critique_do_not_skew_the_specialists(self) -> None:
        gate = _gate(per_run=5.0)
        before = gate.project("quality", "prompt")
        gate.record("prompt", _output("meta_prompter", 3.0))
        gate.record("prompt", _output("critique", 3.0))
        assert gate.project("quality", "prompt") == before
        assert gate.tracker.total() == pytest.approx(6.0, abs=0.01)

    def test_several_prompts_are_projected_together(self) -> None:
        gate = _gate(per_run=0.25)
        assert gate.admit("security", ["p"])
        assert not gate.admit("security", ["p", "p"])

    def test_nothing_to_send_always_fits(self) -> None:
        gate = _gate(per_run=0.0)
        assert gate.admit("security", [])
        assert gate.stop is None

    def test_stop_names_the_window(self) -> None:
        gate = _gate(per_run=100.0, per_hour=0.01)
        assert not gate.admit("security", ["p"])
        assert gate.stop is not None
        assert (gate.stop.window, gate.stop.limit_usd) == ("hour", 0.01)
        assert gate.error().window == "hour"


class TestMeteredAgent:
    @pytest.mark.asyncio
    async def test_unusable_answer_is_booked(self) -> None:
        gate = _gate(per_run=5.0)
        with pytest.raises(AgentError):
            await MeteredAgent(_agent("security", error=AgentError(ERRORS["SPEC-005"])), gate).run("p")
        assert gate.tracker.total() > 0

    @pytest.mark.asyncio
    async def test_refused_call_is_free(self) -> None:
        gate = _gate(per_run=5.0)
        with pytest.raises(SpectraRetryError):
            await MeteredAgent(_agent("security", error=SpectraRetryError(ERRORS["SPEC-003"])), gate).run("p")
        assert gate.tracker.total() == 0

    @pytest.mark.asyncio
    async def test_timeout_is_booked(self) -> None:
        gate = _gate(per_run=5.0)

        async def _hang(_prompt: str) -> None:
            await asyncio.sleep(5)

        slow = _agent("security")
        slow.run.side_effect = _hang
        [result] = await run_specialists([MeteredAgent(slow, gate)], {"security": "p"}, timeout_seconds=0.01)
        assert isinstance(result, TimeoutError)
        assert gate.tracker.total() > 0


# ── Whole pipeline ──────────────────────────────────────────────


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[SqliteCacheAdapter]:
    adapter = SqliteCacheAdapter(db_path=tmp_path / "cache.db")
    adapter.bind_run_context("m", "p", "v1", "0.0.0")
    yield adapter
    adapter.close()


def _key(signature: str) -> RepoCacheKey:
    return RepoCacheKey(
        repo_signature=signature, spectra_version="0.0.0", model_versions="m", prompt_versions="p", schema_version="v1"
    )


def _context(cap: float | None, *, each: float = 1.14, cache: SqliteCacheAdapter | None = None) -> PipelineContext:
    """A run shaped like the live one that went past its $5 cap."""
    git = AsyncMock()
    git.read_file.return_value = "x = 1\n"
    return PipelineContext(
        request=AnalysisRequest(repo_url="https://github.com/t/r"),
        codebase=Codebase(
            repo_url="https://github.com/t/r", repo_name="r", local_path="/repo", file_tree=("src/a.py",)
        ),
        meta_prompter=_agent("meta_prompter", 0.05, raw=_PLAN),
        specialists=[_agent(r, each) for r in _SPECIALISTS],
        critique_agent=_agent("critique", 0.30),
        git_port=git,
        cache_port=cache,
        cache_key_factory=_key if cache else None,
        cost_tracker=InMemoryCostTracker(),
        max_cost_usd=cap,
    )


def _ran(ctx: PipelineContext) -> list[str]:
    agents = [ctx.meta_prompter, *ctx.specialists, ctx.critique_agent]
    return [a.role for a in agents if isinstance(a, AsyncMock) and a.run.called]


def _skipped(report: AnalysisReport) -> tuple[str, ...]:
    assert report.cost_stop is not None
    return report.cost_stop.skipped_agents


@pytest.fixture(params=["cached", "uncached"])
def maybe_cache(request: pytest.FixtureRequest, cache: SqliteCacheAdapter) -> SqliteCacheAdapter | None:
    """Both execution paths: per-batch cache (the default) and ``--no-cache``."""
    return cache if request.param == "cached" else None


class TestPerRunCap:
    @pytest.mark.asyncio
    async def test_stays_under_the_cap_and_keeps_finished_work(self, maybe_cache: SqliteCacheAdapter | None) -> None:
        ctx = _context(5.0, cache=maybe_cache)
        report = await analyze_repository(ctx)
        assert _ran(ctx) == ["meta_prompter", *_SPECIALISTS[:4]]
        assert report.total_cost_usd <= 5.0
        assert _skipped(report) == ("dependency", "performance", "critique")
        assert report.is_degraded
        assert report.degraded_dimensions == ("maintainability", "performance")
        assert report.validation_status == "non-validated:critique-skipped"

    @pytest.mark.asyncio
    async def test_room_for_everything_changes_nothing(self, maybe_cache: SqliteCacheAdapter | None) -> None:
        ctx = _context(50.0, cache=maybe_cache)
        report = await analyze_repository(ctx)
        assert _ran(ctx) == ["meta_prompter", *_SPECIALISTS, "critique"]
        assert report.cost_stop is None
        assert not report.is_degraded
        assert report.validation_status == "validated"

    @pytest.mark.asyncio
    async def test_ledger_counts_planner_and_critique(self) -> None:
        ctx = _context(50.0)
        report = await analyze_repository(ctx)
        assert ctx.cost_tracker is not None
        assert ctx.cost_tracker.total() == pytest.approx(report.total_cost_usd, abs=0.001)

    @pytest.mark.asyncio
    async def test_critique_that_does_not_fit_is_skipped(self) -> None:
        ctx = _context(7.0)  # 0.05 + 6 x 1.14 = 6.89
        report = await analyze_repository(ctx)
        assert _skipped(report) == ("critique",)
        assert report.degraded_dimensions == ()
        assert report.validation_status == "non-validated:critique-skipped"

    @pytest.mark.asyncio
    async def test_quick_run_does_not_list_the_critique(self) -> None:
        ctx = replace(_context(5.0), request=AnalysisRequest(repo_url="https://github.com/t/r", quick=True))
        assert _skipped(await analyze_repository(ctx)) == ("dependency", "performance")

    @pytest.mark.asyncio
    async def test_cap_below_the_planner_spends_nothing(self) -> None:
        ctx = _context(0.01)
        with pytest.raises(BudgetExceededError):
            await analyze_repository(ctx)
        assert _ran(ctx) == []

    @pytest.mark.asyncio
    async def test_no_specialist_fits_means_no_report(self, maybe_cache: SqliteCacheAdapter | None) -> None:
        ctx = _context(0.16, cache=maybe_cache)
        with pytest.raises(BudgetExceededError) as exc:
            await analyze_repository(ctx)
        assert _ran(ctx) == ["meta_prompter"]
        assert exc.value.per_agent == {"meta_prompter": pytest.approx(0.05, abs=0.001)}

    @pytest.mark.asyncio
    async def test_rerun_pays_only_for_what_was_left_out(self, cache: SqliteCacheAdapter) -> None:
        await analyze_repository(_context(5.0, cache=cache))
        again = _context(5.0, cache=cache)
        report = await analyze_repository(again)
        assert _ran(again) == ["meta_prompter", "dependency", "performance", "critique"]
        assert report.cost_stop is None

    @pytest.mark.asyncio
    async def test_cap_is_checked_between_batches(self, cache: SqliteCacheAdapter) -> None:
        """The first specialist's estimate is a guess; its later batches must not run on it."""
        plan = json.dumps({"focus_areas": [{"agent": "security", "files": [f"src/{n}.py"]} for n in "abcd"]})
        ctx = _context(3.0, cache=cache)
        # Only security: a specialist without files would get the whole repo.
        ctx = replace(ctx, meta_prompter=_agent("meta_prompter", 0.05, raw=plan), specialists=[ctx.specialists[1]])
        with pytest.raises(BudgetExceededError):
            await analyze_repository(ctx)
        security = ctx.specialists[0]
        assert isinstance(security, AsyncMock)
        assert security.run.call_count == 1
        # What was paid for is cached: only the other three batches run next time.
        again = _context(50.0, cache=cache)
        again = replace(again, meta_prompter=ctx.meta_prompter, specialists=[again.specialists[1]])
        await analyze_repository(again)
        security = again.specialists[0]
        assert isinstance(security, AsyncMock)
        assert security.run.call_count == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("cap", "second"), [(3.6, None), (50.0, ValueError("bad"))], ids=["cap", "failure"])
    async def test_totals_include_a_half_finished_specialist(
        self, cache: SqliteCacheAdapter, cap: float, second: Exception | None
    ) -> None:
        """Its finished batch is left out of the grade, but it was paid for."""
        files = [("architecture", "a"), ("security", "a"), ("security", "b")]
        plan = json.dumps({"focus_areas": [{"agent": r, "files": [f"src/{n}.py"]} for r, n in files]})
        security = _agent("security", 2.0)
        security.run.side_effect = [_output("security", 2.0), second or _output("security", 2.0)]
        ctx = _context(cap, cache=cache)
        others = [a for a in ctx.specialists if a.role == "architecture"]
        ctx = replace(ctx, meta_prompter=_agent("meta_prompter", 0.05, raw=plan), specialists=[*others, security])
        report = await analyze_repository(ctx)
        assert "security" not in report.agents_used
        extra = 0.30 if second else 0.0  # the critique runs only when no cap was reached
        assert report.total_cost_usd == pytest.approx(0.05 + 1.14 + 2.0 + extra, abs=0.01)
        assert report.total_tokens_used > 3.0 * _TOKENS_PER_USD

    @pytest.mark.asyncio
    async def test_clean_cached_analyses_still_make_a_report(self, cache: SqliteCacheAdapter) -> None:
        await analyze_repository(_context(5.0, cache=cache))  # four clean analyses cached
        ctx = _context(0.15, cache=cache)
        report = await analyze_repository(ctx)
        assert _ran(ctx) == ["meta_prompter"]
        assert _skipped(report) == ("dependency", "performance", "critique")

    @pytest.mark.asyncio
    async def test_paid_planner_failure_is_booked(self) -> None:
        ctx = _context(5.0)
        ctx = replace(ctx, meta_prompter=_agent("meta_prompter", error=ValueError("missing keys")))
        with pytest.raises(ValueError, match="missing keys"):
            await analyze_repository(ctx)
        assert ctx.cost_tracker is not None
        assert ctx.cost_tracker.total() > 0

    @pytest.mark.asyncio
    async def test_paid_critique_failure_is_booked(self) -> None:
        ctx = _context(50.0)
        ctx = replace(ctx, critique_agent=_agent("critique", error=ValueError("missing keys")))
        report = await analyze_repository(ctx)
        assert ctx.cost_tracker is not None
        assert ctx.cost_tracker.total() > report.total_cost_usd + 0.1


class TestPerHourCap:
    @pytest.mark.asyncio
    async def test_counts_earlier_runs(self, tmp_path: Path) -> None:
        db = tmp_path / "cache.db"
        first, second = SqliteCostTracker(db, "one"), SqliteCostTracker(db, "two")
        await analyze_repository(replace(_context(None), cost_tracker=first, max_cost_per_hour=10.0))
        ctx = replace(_context(None), cost_tracker=second, max_cost_per_hour=10.0)
        report = await analyze_repository(ctx)
        assert _ran(ctx) == ["meta_prompter", "architecture", "security"]
        assert report.cost_stop is not None
        assert report.cost_stop.window == "hour"
        assert second.last_hour_total() <= 10.0
        first.close()
        second.close()

    @pytest.mark.asyncio
    async def test_used_up_hour_spends_nothing(self) -> None:
        ctx = replace(_context(None), max_cost_per_hour=1.0)
        assert ctx.cost_tracker is not None
        ctx.cost_tracker.record("earlier", 1.0)
        with pytest.raises(BudgetExceededError) as exc:
            await analyze_repository(ctx)
        assert exc.value.window == "hour"
        assert _ran(ctx) == []
