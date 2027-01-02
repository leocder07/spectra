"""Agent orchestration — parallel execution with failure state machine.

All specialists execute in parallel via ``asyncio.gather`` with a configurable
semaphore. The semaphore bounds concurrency to prevent API rate-limit bursts.

This module is the concurrency core of Spectra's analysis pipeline (Layer 2).
It handles the parallel execution of 6 specialist agents and the failure
state machine that determines pipeline health.

Concurrency model (TRUE PARALLELISM — not sequential):
    - All 6 specialist agents are launched concurrently via ``asyncio.gather``
      with ``return_exceptions=True`` so that individual agent failures do not
      abort the entire batch.
    - A ``asyncio.Semaphore(max_concurrency)`` (default 4) limits the number
      of simultaneous Anthropic API calls, preventing rate-limit bursts when
      analyzing large repositories that generate heavy prompts.
    - Each agent gets an independent ``run_within(120, ...)``
      to prevent any single slow agent from blocking the pipeline. This is
      critical for large repos where a single dimension (e.g. security
      scanning a 10K-file monorepo) could otherwise stall indefinitely.

Failure state machine:
    - 0-1 agent failures → ``"merging"`` state: proceed with available results
      and reweight dimension scores to exclude the failed dimension.
    - 2+ agent failures → ``"degraded"`` state: produce a partial report with
      a degraded quality warning. The pipeline does NOT abort entirely — users
      still get actionable findings from the agents that succeeded.

Performance characteristics:
    - **Parallel I/O**: All 6 agents share the event loop; while one agent
      awaits an API response, others proceed — zero idle CPU time.
    - **Semaphore throttling**: Prevents overwhelming the Anthropic API with
      6 concurrent requests, which could trigger 429 rate limits on large repos.
    - **Bounded latency**: Per-agent ``run_within(120, ...)`` ensures
      the pipeline completes within a bounded time (target: 90s for typical
      repos, up to 120s per agent for very large codebases).
    - **Fault isolation**: ``return_exceptions=True`` avoids cascading failures:
      if one agent hits an OOM or timeout, the other 5 continue unaffected.
    - **No thread overhead**: Pure async/await — no threads, no GIL contention,
      no context-switching overhead.

Dependencies:
    - Imports only from ``spectra.entities`` (Layer 1).
    - Defines the ``AnalysisAgent`` protocol used by the use-case layer to
      decouple from concrete agent implementations in infrastructure.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from spectra.entities.enums import AgentRole, PipelineState
from spectra.entities.models import AgentOutput, BatchPrompt, CacheUsage
from spectra.use_cases.agent_deadline import run_within
from spectra.use_cases.cost_gate import CostGate, MeteredAgent
from spectra.use_cases.interfaces import RateCoordinatorPort

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine


class AnalysisAgent(Protocol):
    """Structural type for any agent that the orchestrator can run.

    Both ``BaseAgent`` subclasses and test doubles satisfy this
    protocol by exposing a ``role`` property and an async ``run``
    method.
    """

    @property
    def role(self) -> AgentRole:
        """The agent's role identifier."""
        ...

    async def run(self, user_prompt: str) -> AgentOutput:
        """Execute the agent and return validated output."""
        ...


async def run_specialists(
    agents: list[AnalysisAgent],
    prompts: dict[AgentRole, str],
    timeout_seconds: float = 120.0,
    max_concurrency: int = 4,
    *,
    rate_coordinator: RateCoordinatorPort | None = None,
) -> list[AgentOutput | Exception]:
    """Run specialist agents in parallel with individual timeouts.

    A semaphore limits concurrent API calls to avoid rate-limit
    bursts. Each agent gets its own timeout.

    Args:
        agents: List of specialist agents to execute.
        prompts: Role-keyed prompt strings for each agent.
        timeout_seconds: Per-agent timeout (default 120s).
        max_concurrency: Maximum concurrent LLM calls.
        rate_coordinator: Optional fleet RPM coordinator (#22, ADR-013).
            When wired, every agent ``acquire(1)``s before calling the
            LLM. ``None`` (default) preserves prior behaviour: only the
            in-process semaphore gates concurrency.

    Returns:
        List of ``AgentOutput`` or ``Exception`` per agent,
        preserving input order.
    """
    # Semaphore limits concurrent API calls to avoid rate-limit bursts
    # on large repos. Default 4 concurrent calls balances throughput
    # vs. Anthropic API rate limits (Tier 2: 4000 RPM).
    # All 6 agents start immediately; the semaphore only gates the LLM call.
    semaphore = asyncio.Semaphore(max_concurrency)

    async def _run_one(agent: AnalysisAgent, prompt: str) -> AgentOutput:
        # Each agent acquires the semaphore before calling the LLM,
        # then gets an independent timeout to prevent stalling. The
        # rate coordinator (when wired) is the fleet-wide back-pressure
        # gate; it must precede the agent.run so we never burn the slot
        # on a request that would have queued behind the cap anyway.
        async with semaphore:
            await gate_rate(rate_coordinator)
            return await _run_with_timeout(agent, prompt, timeout_seconds)

    # Build all coroutines upfront — O(n) list comprehension, no I/O yet
    tasks = [_run_one(agent, prompts.get(agent.role, "")) for agent in agents]
    # asyncio.gather launches ALL tasks concurrently on the event loop.
    # return_exceptions=True: individual failures don't cancel siblings,
    # so the remaining specialists can complete even if one times out
    # or errors. SPEC-007 fires only if 2+ specialists fail (see merge stage).
    raw = await asyncio.gather(*tasks, return_exceptions=True)
    return _to_exception_results(raw)


def _to_exception_results(
    raw: list[AgentOutput | BaseException],
) -> list[AgentOutput | Exception]:
    """Narrow gather results to Exception, re-raising true BaseExceptions.

    ``asyncio.gather(return_exceptions=True)`` also captures
    ``KeyboardInterrupt`` / ``SystemExit`` / ``CancelledError`` — these are
    not recoverable agent failures and must propagate, not be merged.
    """
    results: list[AgentOutput | Exception] = []
    for item in raw:
        if isinstance(item, BaseException) and not isinstance(item, Exception):
            raise item
        results.append(item)
    return results


async def _run_with_timeout(agent: AnalysisAgent, prompt: str, timeout_seconds: float) -> AgentOutput:
    """Run one agent within its deadline and name the limit on timeout.

    A bare ``TimeoutError`` stringifies to ``""``, which left the progress
    line reading "failed:" with no reason.
    """
    try:
        return await run_within(timeout_seconds, agent.run(prompt))
    except TimeoutError as exc:
        msg = f"timed out after {timeout_seconds:g}s"
        raise TimeoutError(msg) from exc


async def gate_rate(rate_coordinator: RateCoordinatorPort | None) -> None:
    """Await one token from the coordinator, or return immediately when unwired.

    Centralised so every runner has one canonical seam for the
    fleet-RPM gate (capability #22, ADR-013).
    """
    if rate_coordinator is None:
        return
    await rate_coordinator.acquire(1)


@dataclass(frozen=True)
class _BatchExecConfig:
    """Bundled config for batched specialist execution.

    Bundling keeps ``run_specialists_batched`` and helpers within the
    ≤3-parameter rule (Fowler: Replace Long Parameter List with Parameter Object).
    """

    semaphore: asyncio.Semaphore
    timeout_seconds: float
    rate_coordinator: RateCoordinatorPort | None = None


async def run_specialists_batched(
    agents: list[AnalysisAgent],
    fresh_batches: dict[AgentRole, list[BatchPrompt]],
    timeout_seconds: float = 120.0,
    max_concurrency: int = 4,
    *,
    rate_coordinator: RateCoordinatorPort | None = None,
) -> dict[AgentRole, AgentOutput | Exception]:
    """Run only the fresh batches for each specialist, gathered in parallel.

    Phase 3 entry point. For each (agent, batch) pair the agent's
    ``run`` is invoked with the batch's prompt; results are merged
    into a single ``AgentOutput`` per agent so the rest of the
    pipeline (merge, scoring, critique) is unchanged.

    When ``rate_coordinator`` is wired (capability #22, ADR-013) every
    (agent x batch) call awaits one token before issuing its LLM
    request — fleet-wide back-pressure for batched mode.
    """
    config = _BatchExecConfig(
        semaphore=asyncio.Semaphore(max_concurrency),
        timeout_seconds=timeout_seconds,
        rate_coordinator=rate_coordinator,
    )
    tasks = _schedule_batch_tasks(agents, fresh_batches, config)
    flat = await asyncio.gather(*tasks, return_exceptions=True)
    return _collapse_batch_results(agents, fresh_batches, flat)


async def _run_one_batch(
    agent: AnalysisAgent,
    prompt: str,
    config: _BatchExecConfig,
) -> AgentOutput:
    """Acquire the semaphore + rate token, then run a batched call with timeout."""
    async with config.semaphore:
        await gate_rate(config.rate_coordinator)
        return await _run_with_timeout(agent, prompt, config.timeout_seconds)


def _schedule_batch_tasks(
    agents: list[AnalysisAgent],
    fresh_batches: dict[AgentRole, list[BatchPrompt]],
    config: _BatchExecConfig,
) -> list[Coroutine[object, object, AgentOutput]]:
    """Build the list of asyncio coroutines, one per (agent x batch) pair."""
    tasks: list[Coroutine[object, object, AgentOutput]] = []
    for agent in agents:
        tasks.extend(_run_one_batch(agent, b.prompt_text, config) for b in fresh_batches.get(agent.role, []))
    return tasks


def _collapse_batch_results(
    agents: list[AnalysisAgent],
    fresh_batches: dict[AgentRole, list[BatchPrompt]],
    flat: list[AgentOutput | BaseException],
) -> dict[AgentRole, AgentOutput | Exception]:
    """Merge per-batch outputs into one AgentOutput per agent role.

    Failures bubble through unchanged so the use case treats them as
    specialist failures and skips the cache write for that agent.
    """
    results: dict[AgentRole, AgentOutput | Exception] = {}
    cursor = 0
    for agent in agents:
        batches = fresh_batches.get(agent.role, [])
        slice_ = flat[cursor : cursor + len(batches)]
        cursor += len(batches)
        results[agent.role] = merge_batches(agent.role, slice_)
    return results


def _reraise_true_base_exceptions(items: list[AgentOutput | BaseException]) -> None:
    """Propagate KeyboardInterrupt / SystemExit / CancelledError from a batch."""
    for item in items:
        if isinstance(item, BaseException) and not isinstance(item, Exception):
            raise item


def merge_batches(
    role: AgentRole,
    batch_results: list[AgentOutput | BaseException],
) -> AgentOutput | Exception:
    """Combine per-batch AgentOutputs into one; first exception wins."""
    first_error = next((r for r in batch_results if isinstance(r, Exception)), None)
    if first_error is not None:
        return first_error
    _reraise_true_base_exceptions(batch_results)
    outputs = [r for r in batch_results if isinstance(r, AgentOutput)]
    return AgentOutput(
        agent_role=role,
        findings=tuple(f for o in outputs for f in o.findings),
        tokens_used=sum(o.tokens_used for o in outputs),
        duration_seconds=sum(o.duration_seconds for o in outputs),
        raw_response="{}",
        cache_usage=CacheUsage(
            read_tokens=sum(o.cache_usage.read_tokens for o in outputs),
            creation_tokens=sum(o.cache_usage.creation_tokens for o in outputs),
        ),
    )


async def run_specialists_with_budget(
    agents: list[AnalysisAgent],
    prompts: dict[AgentRole, list[str]],
    run_one: Callable[[MeteredAgent], Awaitable[AgentOutput | Exception]],
    *,
    gate: CostGate,
) -> dict[AgentRole, AgentOutput | Exception]:
    """Run specialists one at a time while they fit the cost caps (SPEC-014).

    Sequential on purpose: the gate must see what one specialist cost before
    it admits the next. A specialist that does not fit gets a
    ``BudgetExceededError`` as its result instead of ending the run, so the
    finished analyses still reach the report. One with nothing left to run
    (all of it cached) always passes.

    Args:
        agents: Specialists to execute, in run order.
        prompts: Every prompt each specialist is about to send.
        run_one: Executes one specialist, booking its cost on ``gate``.
        gate: Projects calls and enforces the caps.
    """
    results: dict[AgentRole, AgentOutput | Exception] = {}
    for agent in agents:
        if gate.admit(agent.role, prompts.get(agent.role, [])):
            results[agent.role] = await run_one(MeteredAgent(agent, gate))
        else:
            results[agent.role] = gate.error()
    return results


def evaluate_results(
    results: list[AgentOutput | Exception],
    roles: list[AgentRole],
) -> tuple[list[AgentOutput], list[AgentRole], PipelineState]:
    """Apply the failure state machine to agent results.

    Args:
        results: Outputs or exceptions from ``run_specialists``.
        roles: Ordered role list matching the results.

    Returns:
        A 3-tuple of (successes, failed_roles, next_state):
        - 0-1 failures → ``"merging"`` (reweight later)
        - 2+ failures → ``"degraded"`` (partial report)
    """
    successes: list[AgentOutput] = []
    failed_roles: list[AgentRole] = []

    # O(n) single-pass classification — no re-iteration needed
    for result, role in zip(results, roles, strict=True):
        if isinstance(result, Exception):
            failed_roles.append(role)
        else:
            successes.append(result)

    if len(failed_roles) >= 2:
        return successes, failed_roles, "degraded"
    return successes, failed_roles, "merging"
