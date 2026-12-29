"""Request settings that some selectable Claude models reject.

The API answers an unsupported setting with a 400, so the Anthropic
adapters pass every request through these helpers. Models not listed here
are sent exactly what the caller asked for.

Sources (checked Dec 2026):
    - https://platform.claude.com/docs/en/build-with-claude/effort
    - https://platform.claude.com/docs/en/build-with-claude/task-budgets
    - https://platform.claude.com/docs/en/build-with-claude/thinking/reference/configuration
"""

from __future__ import annotations

_HAIKU_4_5 = "claude-haiku-4-5"

_NO_EFFORT: frozenset[str] = frozenset({_HAIKU_4_5})
_NO_ADAPTIVE_THINKING: frozenset[str] = frozenset({_HAIKU_4_5})
_NO_TASK_BUDGET: frozenset[str] = frozenset({"claude-opus-4-6", "claude-sonnet-4-6", _HAIKU_4_5})
_MAX_OUTPUT_TOKENS: dict[str, int] = {_HAIKU_4_5: 64_000}

# Fixed thinking budget for models without adaptive thinking. The API needs
# at least 1,024 and less than ``max_tokens``.
_MIN_THINKING_BUDGET = 1_024
_THINKING_BUDGET = 16_000


def supported_effort(model: str, effort: str | None) -> str | None:
    """Return ``effort``, or ``None`` when ``model`` has no effort setting."""
    return None if model in _NO_EFFORT else effort


def supported_task_budget(model: str, tokens: int | None) -> int | None:
    """Return ``tokens``, or ``None`` when ``model`` has no task budgets."""
    return None if model in _NO_TASK_BUDGET else tokens


def supported_max_tokens(model: str, max_tokens: int) -> int:
    """Cap ``max_tokens`` at the most output ``model`` can produce."""
    return min(max_tokens, _MAX_OUTPUT_TOKENS.get(model, max_tokens))


def thinking_config(model: str, max_tokens: int) -> dict[str, object] | None:
    """Return the ``thinking`` setting ``model`` accepts, or ``None`` to omit it."""
    if model not in _NO_ADAPTIVE_THINKING:
        return {"type": "adaptive", "display": "summarized"}
    budget = min(_THINKING_BUDGET, max_tokens // 2)
    if budget < _MIN_THINKING_BUDGET:
        return None
    return {"type": "enabled", "budget_tokens": budget}


__all__ = ["supported_effort", "supported_max_tokens", "supported_task_budget", "thinking_config"]
