"""Retry decorator — exponential backoff for transient LLM failures.

Wraps any ``LLMGateway`` and intercepts ``SpectraRetryError`` to apply
exponential backoff with jitter (1s, 2s, 4s). Non-retryable errors
propagate immediately.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable, Coroutine
from dataclasses import dataclass

from spectra.entities.errors import SpectraRetryError
from spectra.entities.models import CacheUsage
from spectra.use_cases.agent_deadline import deadline_paused
from spectra.use_cases.interfaces import LLMGateway, RateCoordinatorPort

__all__ = ["RetryDecorator", "RetryPolicy", "SpectraRetryError"]

# Async callable that accepts keyword args and returns str
_AsyncAnalyzeFn = Callable[..., Coroutine[None, None, str]]


@dataclass(frozen=True)
class RetryPolicy:
    """How often to try again, and the first wait in seconds (it doubles each time)."""

    max_retries: int = 3
    backoff_base: float = 1.0


class RetryDecorator:
    """Wraps an LLMGateway with exponential backoff: 1s, 2s, 4s.

    Only retries when ``SpectraRetryError.error.retryable`` is True.
    Non-retryable errors raise immediately.
    """

    def __init__(
        self,
        inner: LLMGateway,
        policy: RetryPolicy | None = None,
        rate_coordinator: RateCoordinatorPort | None = None,
    ) -> None:
        """Initialize the retry wrapper.

        Args:
            inner: Underlying LLM gateway to wrap.
            policy: Number of retries and waiting time.
            rate_coordinator: Request limit to respect before each retry. The
                pipeline already took a token for the first attempt.
        """
        self._inner = inner
        self._policy = policy or RetryPolicy()
        self._rate_coordinator = rate_coordinator

    @property
    def last_usage(self) -> tuple[int, int]:
        """Propagate token usage from the inner gateway."""
        return getattr(self._inner, "last_usage", (0, 0))

    @property
    def last_cache_usage(self) -> CacheUsage:
        """Propagate prompt-cache token counters from the inner gateway."""
        return getattr(self._inner, "last_cache_usage", CacheUsage())

    async def analyze(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int,
        effort: str | None = None,
        cache_breakpoint_index: int | None = None,
    ) -> str:
        """Analyze with automatic retry on transient failures."""
        return await self._retry(
            self._inner.analyze,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=model,
            max_tokens=max_tokens,
            effort=effort,
            cache_breakpoint_index=cache_breakpoint_index,
        )

    async def analyze_with_thinking(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int,
        effort: str | None = None,
        task_budget_tokens: int | None = None,
        cache_breakpoint_index: int | None = None,
    ) -> str:
        """Analyze with thinking, with automatic retry on transient failures."""
        return await self._retry(
            self._inner.analyze_with_thinking,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=model,
            max_tokens=max_tokens,
            effort=effort,
            task_budget_tokens=task_budget_tokens,
            cache_breakpoint_index=cache_breakpoint_index,
        )

    async def _retry(
        self,
        fn: _AsyncAnalyzeFn,
        **kwargs: object,
    ) -> str:
        last_error: Exception = RuntimeError("No attempts made")
        for attempt in range(self._policy.max_retries + 1):
            try:
                return await fn(**kwargs)
            except SpectraRetryError as exc:
                last_error = exc
                if not exc.error.retryable:
                    raise
                if attempt < self._policy.max_retries:
                    delay = self._policy.backoff_base * (2**attempt)
                    jitter = random.uniform(0, delay * 0.5)  # noqa: S311
                    await asyncio.sleep(delay + jitter)
                    if self._rate_coordinator is not None:
                        async with deadline_paused():
                            await self._rate_coordinator.acquire(1)
        raise last_error
