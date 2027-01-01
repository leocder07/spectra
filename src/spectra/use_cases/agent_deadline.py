"""The time limit of one agent, which waiting for a rate token does not use up.

The first rate token is taken before the limit starts. A retry happens inside
the agent's call, so its wait has to stop the clock instead.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable

_DEADLINE: ContextVar[asyncio.Timeout | None] = ContextVar("spectra_agent_deadline", default=None)


async def run_within[T](seconds: float, work: Awaitable[T]) -> T:
    """Await ``work``; raise ``TimeoutError`` once it has used up ``seconds``."""
    async with asyncio.timeout(seconds) as deadline:
        token = _DEADLINE.set(deadline)
        try:
            return await work
        finally:
            _DEADLINE.reset(token)


@asynccontextmanager
async def deadline_paused() -> AsyncIterator[None]:
    """Stop the clock of the surrounding :func:`run_within`, if there is one."""
    deadline = _DEADLINE.get()
    until = None if deadline is None or deadline.expired() else deadline.when()
    if deadline is None or until is None:
        yield
        return
    clock = asyncio.get_running_loop().time
    left = until - clock()
    deadline.reschedule(None)
    try:
        yield
    finally:
        deadline.reschedule(clock() + left)


__all__ = ["deadline_paused", "run_within"]
