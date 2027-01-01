"""Closes everything one run opened, whatever goes wrong on the way.

The composition root registers each resource as soon as it is open. When
the run ends, or fails while it is still being set up, every registered
resource is closed, the latest first.
"""

from __future__ import annotations

import inspect
import logging
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

_LOG = logging.getLogger("spectra")


class RunResources:
    """An exit stack on which a failed close is logged and never raised.

    A close that fails must not stop the next one, hide the error that ended
    the run, or fail a run that has already written its report.
    """

    def __init__(self) -> None:
        self._stack = AsyncExitStack[None]()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._stack.__aexit__(exc_type, exc, traceback)

    def defer(self, close: Callable[[], object]) -> None:
        """Call ``close`` at the end of the run. It may be sync or async."""
        self._stack.push_async_callback(_close_quietly, close)

    def own[T](self, resource: T) -> T:
        """Close ``resource`` at the end of the run, if it can be closed."""
        close = getattr(resource, "aclose", None) or getattr(resource, "close", None)
        if close is not None:
            self.defer(close)
        return resource


async def _close_quietly(close: Callable[[], object]) -> None:
    """Run one close and log a failure instead of raising it."""
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        _LOG.warning("Cleanup step failed: %s", type(exc).__name__)
        _LOG.debug("Cleanup failure details", exc_info=True)


__all__ = ["RunResources"]
