"""OpenAI API adapter — implements the LLMGateway Protocol via the Responses API.

Sibling of ``AnthropicAdapter`` (ADR-026 sibling-adapter pattern). Selected
at the composition root with ``--provider openai`` (env:
``SPECTRA_PROVIDER``). Wrapped by the same decorator chain:
``LoggingDecorator → RetryDecorator → OpenAIAdapter``.

The ``openai`` SDK is a runtime dependency next to ``anthropic``; the two
SDKs share almost all of their transitive dependencies (httpx, pydantic,
anyio, jiter, distro), so the install cost is one package.

Feature mapping from the Anthropic-shaped ``LLMGateway`` call:
    - ``system_prompt`` → ``instructions``; ``user_prompt`` → ``input``.
    - ``effort`` → ``reasoning.effort``. Spectra's levels
      (``low|medium|high|xhigh|max``) are OpenAI's levels too.
    - ``max_tokens`` → ``max_output_tokens`` plus a fixed reasoning
      headroom, because OpenAI bills hidden reasoning tokens against the
      same cap and would otherwise truncate the visible answer.
    - ``analyze_with_thinking`` → the same call. OpenAI reasoning models
      always reason; there is no separate adaptive-thinking switch and no
      ``task_budget`` equivalent, so ``task_budget_tokens`` is ignored.
    - ``cache_breakpoint_index`` → ``prompt_cache_key``. OpenAI caches
      prompt prefixes automatically; a key derived from the cacheable
      prefix routes calls that share it to the same cache.
    - Usage: ``input_tokens_details.cached_tokens`` → ``CacheUsage.read_tokens``.
      OpenAI does not bill cache writes separately, so ``creation_tokens`` is 0.

Security:
    - ``store=False`` on every request: OpenAI does not keep the analyzed
      source as a stored response.
    - The API key is passed to the SDK only; it is never logged.
"""

from __future__ import annotations

import logging
from hashlib import blake2b

import httpx
import openai
from openai.types.responses import Response, ResponseUsage
from openai.types.shared import ReasoningEffort
from openai.types.shared_params import Reasoning

from spectra.entities.errors import ERRORS, SpectraRetryError
from spectra.entities.models import CacheUsage

_log = logging.getLogger("spectra.adapter")

_MAX_CONNECTIONS = 10
# Reasoning tokens count against ``max_output_tokens``. Spectra's agents
# size ``max_tokens`` for the visible JSON answer, so add headroom for the
# hidden reasoning on top.
_REASONING_HEADROOM_TOKENS = 16_000
_PLACEHOLDER_KEYS = frozenset({"sk-your-key-here", "your-key-here", ""})
# Spectra's ``EffortLevel`` values map 1:1 onto OpenAI's reasoning efforts.
_EFFORTS: dict[str, ReasoningEffort] = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}


def _validate_key(api_key: str) -> None:
    """Reject empty or placeholder keys before any network call."""
    if api_key.strip() in _PLACEHOLDER_KEYS:
        msg = "OPENAI_API_KEY is missing or contains a placeholder value"
        raise ValueError(msg)


def _prompt_cache_key(system_prompt: str, cache_breakpoint_index: int | None) -> str | None:
    """Derive a stable cache-routing key from the cacheable prompt prefix."""
    if cache_breakpoint_index is None or cache_breakpoint_index <= 0:
        return None
    prefix = system_prompt[:cache_breakpoint_index]
    return "spectra-" + blake2b(prefix.encode("utf-8"), digest_size=16).hexdigest()


def _read_usage(usage: ResponseUsage | None) -> tuple[tuple[int, int], CacheUsage]:
    """Extract ``(input, output)`` tokens and cache reads from a usage block."""
    if usage is None:
        return (0, 0), CacheUsage()
    cached = usage.input_tokens_details.cached_tokens or 0
    return (usage.input_tokens, usage.output_tokens), CacheUsage(creation_tokens=0, read_tokens=cached)


def _extract_text(response: Response) -> str:
    """Return the response's visible text and warn when it was cut short."""
    if response.status == "incomplete":
        reason = response.incomplete_details.reason if response.incomplete_details else "unknown"
        _log.warning("OpenAI response incomplete: %s", reason)
    text = response.output_text
    if not text.strip():
        _log.warning("OpenAI call returned empty text")
    return text


class OpenAIAdapter:
    """Async OpenAI client implementing the LLMGateway protocol.

    Not used directly: ``main.py`` wraps it with
    ``LoggingDecorator → RetryDecorator``, which retries SPEC-002
    (connection) and SPEC-003 (rate limit) with exponential backoff.
    """

    def __init__(self, api_key: str) -> None:
        """Initialize the adapter with an OpenAI API key.

        Args:
            api_key: OpenAI API key.

        Raises:
            ValueError: If the key is empty or a placeholder value.
        """
        _validate_key(api_key)
        limits = httpx.Limits(max_connections=_MAX_CONNECTIONS, max_keepalive_connections=_MAX_CONNECTIONS)
        # max_retries=0: RetryDecorator owns retries (SPEC-002/003); SDK
        # retries on top would multiply the backoff.
        self._client = openai.AsyncOpenAI(
            api_key=api_key,
            http_client=httpx.AsyncClient(limits=limits),
            max_retries=0,
        )
        self._closed = False
        self._last_usage: tuple[int, int] = (0, 0)
        self._last_cache_usage: CacheUsage = CacheUsage()

    @property
    def last_usage(self) -> tuple[int, int]:
        """(input_tokens, output_tokens) from the most recent API call."""
        return self._last_usage

    @property
    def last_cache_usage(self) -> CacheUsage:
        """Prompt-cache counters for the most recent call (reads only)."""
        return self._last_cache_usage

    async def analyze(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int,
        effort: str | None = None,
        cache_breakpoint_index: int | None = None,
    ) -> str:
        """Send one Responses API request and return its text.

        Raises:
            SpectraRetryError: On connection, server or rate-limit errors.
            ValueError: On an invalid API key.
        """
        response = await self._create(
            model,
            {"instructions": system_prompt, "input": user_prompt},
            (max_tokens, effort, _prompt_cache_key(system_prompt, cache_breakpoint_index)),
        )
        self._last_usage, self._last_cache_usage = _read_usage(response.usage)
        return _extract_text(response)

    async def analyze_with_thinking(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int,
        effort: str | None = None,
        task_budget_tokens: int | None = None,  # no OpenAI equivalent
        cache_breakpoint_index: int | None = None,
    ) -> str:
        """Same call as :meth:`analyze`: OpenAI reasoning models always reason."""
        return await self.analyze(system_prompt, user_prompt, model, max_tokens, effort, cache_breakpoint_index)

    async def close(self) -> None:
        """Close the underlying HTTP client and release the connection pool."""
        self._closed = True
        await self._client.close()

    def __del__(self) -> None:
        """Warn if the client was not explicitly closed."""
        if not getattr(self, "_closed", True):
            _log.warning("OpenAIAdapter was not closed — call close()")

    async def _create(
        self,
        model: str,
        prompts: dict[str, str],
        limits: tuple[int, str | None, str | None],
    ) -> Response:
        """Call ``responses.create`` and map SDK errors to Spectra errors.

        ``limits`` is ``(max_tokens, effort, prompt_cache_key)``.
        """
        max_tokens, effort, cache_key = limits
        reasoning: Reasoning | openai.Omit = {"effort": _EFFORTS[effort]} if effort else openai.omit
        try:
            return await self._client.responses.create(
                model=model,
                instructions=prompts["instructions"],
                input=prompts["input"],
                max_output_tokens=max_tokens + _REASONING_HEADROOM_TOKENS,
                reasoning=reasoning,
                prompt_cache_key=cache_key if cache_key is not None else openai.omit,
                store=False,
            )
        except openai.AuthenticationError as exc:
            msg = "Invalid API key — check OPENAI_API_KEY"
            raise ValueError(msg) from exc
        except openai.RateLimitError as exc:
            raise SpectraRetryError(ERRORS["SPEC-003"]) from exc
        except (openai.APIConnectionError, openai.InternalServerError) as exc:
            raise SpectraRetryError(ERRORS["SPEC-002"]) from exc
