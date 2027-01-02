"""Cost gate: decides before each agent call whether it still fits the caps.

One ``CostGate`` serves one run and enforces ``--max-cost-usd`` (this run)
and ``--max-cost-per-hour`` (every run recorded in the last hour). All eight
agents go through it: ``admit`` projects a call before it is made, and
``record`` books what it cost afterwards.

A projection is the prompt's size plus an allowance for everything the prompt
does not show (system prompt, output, thinking). The specialists' allowance
starts from a default and is then replaced by the largest one seen in this
run, so later projections follow what the repository really costs. It stays an
estimate: one unusually long answer can still end slightly over a cap.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from spectra.entities.errors import AgentError, BudgetExceededError
from spectra.entities.models import AgentOutput, CostLimitStop, estimate_cost

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from spectra.entities.enums import AgentRole, CostWindow
    from spectra.use_cases.interfaces import CostTrackerPort
    from spectra.use_cases.orchestrate_agents import AnalysisAgent

# Source code runs at 3 to 4 characters per token; the low end overestimates.
_CHARS_PER_TOKEN = 3
_SPECIALIST_ALLOWANCE = 16_000
_PLANNER_ALLOWANCE = 16_000  # its max_tokens
_CRITIQUE_ALLOWANCE = 32_000  # half its max_tokens; it thinks before answering


@dataclass(frozen=True)
class CostLimits:
    """The caps for one run, in USD. ``None`` means no cap."""

    per_run: float | None = None
    per_hour: float | None = None

    @property
    def is_set(self) -> bool:
        """True when at least one cap applies."""
        return self.per_run is not None or self.per_hour is not None


@dataclass
class CostGate:
    """Projects, admits and books agent calls against ``limits``.

    ``models`` says which model each agent runs on, so a projection uses that
    model's price. An agent left out is priced as the default model.
    """

    tracker: CostTrackerPort
    limits: CostLimits
    models: Mapping[AgentRole, str] = field(default_factory=dict)
    _specialist_allowance: int | None = None
    _hit: CostWindow | None = None
    _skipped: list[AgentRole] = field(default_factory=list)
    _unused: list[AgentOutput] = field(default_factory=list)

    @property
    def stop(self) -> CostLimitStop | None:
        """What the cap left out, or ``None`` when every call fitted."""
        if self._hit is None:
            return None
        return CostLimitStop(
            window=self._hit,
            spent_usd=self._spent(self._hit),
            limit_usd=self._limit(self._hit) or 0.0,
            skipped_agents=tuple(self._skipped),
        )

    @property
    def paid_but_unused(self) -> tuple[AgentOutput, ...]:
        """Finished calls whose specialist did not finish: billed, not graded."""
        return tuple(self._unused)

    def set_aside(self, outputs: Sequence[AgentOutput], reason: Exception) -> Exception:
        """Keep ``outputs`` for the usage totals only and return ``reason``."""
        self._unused.extend(outputs)
        return reason

    def admit(self, role: AgentRole, prompts: Sequence[str]) -> bool:
        """Return True when a call per prompt fits; otherwise note the skip."""
        if not prompts:
            return True
        projected = sum(self.project(role, p) for p in prompts)
        hit = self._window_exceeded_by(projected)
        if hit is None:
            return True
        self._hit = self._hit or hit
        self._skipped.append(role)
        return False

    def skip(self, role: AgentRole) -> None:
        """Note an agent left out because the cap already stopped the run."""
        self._skipped.append(role)

    def project(self, role: AgentRole, prompt: str) -> float:
        """Estimate in USD what one call to ``role`` with ``prompt`` will cost."""
        tokens = len(prompt) // _CHARS_PER_TOKEN + self._allowance(role)
        return _cost(role, tokens, self.models.get(role))

    def record(self, prompt: str, output: AgentOutput) -> None:
        """Book a finished call and learn from it."""
        self.tracker.record(output.agent_role, estimate_cost((output,)))
        if output.agent_role in ("meta_prompter", "critique"):
            return
        seen = output.tokens_used - len(prompt) // _CHARS_PER_TOKEN
        self._specialist_allowance = max(seen, self._specialist_allowance or 0)

    @contextmanager
    def book_failure(self, role: AgentRole, prompt: str) -> Iterator[None]:
        """Book the projected cost if the call in this block fails after billing.

        A timeout (seen here as a cancellation) and an answer that does not
        parse or validate are billed. A call the API refused is not.
        """
        try:
            yield
        except (AgentError, ValueError, TypeError, asyncio.CancelledError):
            self.tracker.record(role, self.project(role, prompt))
            raise

    def error(self) -> BudgetExceededError:
        """Build the SPEC-014 error for the cap that was hit."""
        if self.stop is None:
            msg = "no cost cap was hit"
            raise RuntimeError(msg)
        per_agent = getattr(self.tracker, "per_agent", None)
        return BudgetExceededError(self.stop, {} if per_agent is None else cast("dict[str, float]", per_agent()))

    def _allowance(self, role: AgentRole) -> int:
        if role == "meta_prompter":
            return _PLANNER_ALLOWANCE
        if role == "critique":
            return _CRITIQUE_ALLOWANCE
        return _SPECIALIST_ALLOWANCE if self._specialist_allowance is None else self._specialist_allowance

    def _window_exceeded_by(self, projected: float) -> CostWindow | None:
        if self.limits.per_run is not None and self.tracker.would_exceed(projected, self.limits.per_run):
            return "run"
        if self.limits.per_hour is not None and self.tracker.last_hour_total() + projected > self.limits.per_hour:
            return "hour"
        return None

    def _limit(self, window: CostWindow) -> float | None:
        return self.limits.per_run if window == "run" else self.limits.per_hour

    def _spent(self, window: CostWindow) -> float:
        return self.tracker.total() if window == "run" else self.tracker.last_hour_total()


@dataclass(frozen=True)
class MeteredAgent:
    """An agent whose every call is booked on the gate."""

    inner: AnalysisAgent
    gate: CostGate

    @property
    def role(self) -> AgentRole:
        """The wrapped agent's role."""
        return self.inner.role

    async def run(self, user_prompt: str) -> AgentOutput:
        """Run the wrapped agent and book the cost, also when it fails."""
        with self.gate.book_failure(self.role, user_prompt):
            output = await self.inner.run(user_prompt)
        self.gate.record(user_prompt, output)
        return output


def _cost(role: AgentRole, tokens: int, model: str | None) -> float:
    """Price ``tokens`` exactly as the report does."""
    output = AgentOutput(
        agent_role=role,
        findings=(),
        tokens_used=tokens,
        duration_seconds=0.0,
        raw_response="",
        model=model,
    )
    return estimate_cost((output,))


__all__ = ["CostGate", "CostLimits", "MeteredAgent"]
