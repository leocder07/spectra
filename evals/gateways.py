"""LLM gateways that replay stored responses or capture new ones.

``ReplayGateway`` holds no client and no key, so a replay cannot reach a
model. ``CapturingGateway`` wraps a gateway the caller supplies; nothing in
this package builds a live one.

The gateway methods exceed the project's 3-parameter limit because they
implement ``LLMGateway``, whose signature the agents call.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Protocol

from evals.models import EvalError, SetKind, StoredResponse
from spectra.use_cases.interfaces import LLMGateway

# SpecialistAgent mints a random fence token per call (ADR-011).
_NONCE = re.compile(r"(SPECTRA-DATA|findings_data|repository_file_tree|prior_context)-[A-Za-z0-9_-]+(?=>)")


def prompt_sha256(system_prompt: str, user_prompt: str) -> str:
    """Hash both prompts, ignoring the per-call fence token."""
    stable = _NONCE.sub(r"\1-NONCE", user_prompt)
    return hashlib.sha256(json.dumps([system_prompt, stable]).encode()).hexdigest()


class EvalGateway(LLMGateway, Protocol):
    """A single-agent gateway that can say why its result is unusable."""

    problem: str | None


class _SingleCallGateway:
    """Send both gateway methods through one ``_respond``."""

    async def analyze(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int,
        effort: str | None = None,
        cache_breakpoint_index: int | None = None,
    ) -> str:
        """Answer a standard request."""
        return await self._respond(system_prompt, user_prompt)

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
        """Answer a CritiqueAgent request."""
        return await self._respond(system_prompt, user_prompt)

    async def _respond(self, system_prompt: str, user_prompt: str) -> str:
        raise NotImplementedError


class ReplayGateway(_SingleCallGateway):
    """Return one agent's stored response.

    A recorded response only describes the prompt it answered. If the prompt
    has changed since, ``problem`` is set and the call raises. The pipeline
    swallows agent errors, so callers must check ``problem`` afterwards.
    """

    def __init__(self, stored: StoredResponse, kind: SetKind) -> None:
        self._stored = stored
        self._kind = kind
        self.problem: str | None = None

    async def _respond(self, system_prompt: str, user_prompt: str) -> str:
        if self._kind == "recorded" and self._stored.prompt_sha256 != prompt_sha256(system_prompt, user_prompt):
            self.problem = "prompt changed since the response was recorded; record the set again"
            raise EvalError(self.problem)
        response = self._stored.response
        return response if isinstance(response, str) else json.dumps(response)


class CapturingGateway:
    """Forward calls to ``inner`` and keep the last response with its provenance."""

    def __init__(self, inner: LLMGateway) -> None:
        self._inner = inner
        self.problem: str | None = None
        self.captured: StoredResponse | None = None

    async def analyze(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int,
        effort: str | None = None,
        cache_breakpoint_index: int | None = None,
    ) -> str:
        """Forward a standard request."""
        text = await self._inner.analyze(system_prompt, user_prompt, model, max_tokens, effort, cache_breakpoint_index)
        self._capture(text, prompt_sha256(system_prompt, user_prompt), (model, effort))
        return text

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
        """Forward a CritiqueAgent request."""
        text = await self._inner.analyze_with_thinking(
            system_prompt, user_prompt, model, max_tokens, effort, task_budget_tokens, cache_breakpoint_index
        )
        self._capture(text, prompt_sha256(system_prompt, user_prompt), (model, effort))
        return text

    def _capture(self, text: str, sha: str, run_config: tuple[str, str | None]) -> None:
        model, effort = run_config
        self.captured = StoredResponse(response=text, model=model, effort=effort, prompt_sha256=sha)
