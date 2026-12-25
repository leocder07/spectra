"""Navigation helpers over :class:`ScanNode` trees and AI-step recognition.

Layer 2 — pure functions, no I/O.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from spectra.entities.ai_lint import AgentFile, ScanEntry, ScanNode

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_MAX_RESOLVE_DEPTH = 3

AI_ACTION_PREFIXES: tuple[str, ...] = (
    "anthropics/claude-code-action",
    "anthropics/claude-code-base-action",
    "openai/codex-action",
    "google-github-actions/run-gemini-cli",
    "actions/ai-inference",
    "leocder07/spectra",
    "qodo-ai/pr-agent",
    "the-pr-agent/pr-agent",
    "coderabbitai/ai-pr-reviewer",
)
# These actions refuse actors without write access unless an allow input is set.
_SELF_GATED_ACTIONS: tuple[str, ...] = ("anthropics/claude-code-action@", "openai/codex-action@")
_ALLOW_INPUTS = frozenset({"allowed_non_write_users", "allowed_bots", "allow-users", "allow-bots", "allow-bot-users"})
# Spectra's own Action runs no model in its keyless mode.
_SPECTRA_ACTION = "leocder07/spectra@"
_AI_CLI = re.compile(
    r"@anthropic-ai/claude-code"
    r"|\bclaude\b[^\n]*\s(?:-p|--print)\b"
    r"|\bcodex\s+exec\b"
    r"|\bgemini\b[^\n]*\s(?:-p|--prompt)\b"
    r"|\baider\b[^\n]*\s(?:-m|--message)\b"
    r"|\bopencode\s+run\b"
    r"|\bgh\s+copilot\b"
    r"|api\.anthropic\.com|api\.openai\.com"
)
# A model-provider name plus a key-like suffix; GitHub tokens that merely
# mention a provider (``GEMINI_CLI_ROBOT_GITHUB_PAT``) are not model keys.
AI_SECRET = re.compile(
    r"secrets\.(?!\w*GITHUB)\w*(?:ANTHROPIC|CLAUDE|OPENAI|GEMINI|MISTRAL|OPENROUTER|DEEPSEEK|GROQ)"
    r"\w*(?:API_KEY|_KEY|TOKEN)\b",
    re.IGNORECASE,
)


def entry(node: ScanNode | None, key: str) -> ScanEntry | None:
    """Return the mapping entry for ``key``, or ``None``."""
    if node is None or node.kind != "map":
        return None
    return next((e for e in node.entries if e.key == key), None)


def child(node: ScanNode | None, key: str) -> ScanNode | None:
    """Return the value node for ``key``, or ``None``."""
    found = entry(node, key)
    return found.value if found else None


def text_of(node: ScanNode | None, key: str) -> str:
    """Return a scalar child as text ("" when absent or not a scalar)."""
    value = child(node, key)
    return value.scalar if value is not None and value.kind == "scalar" else ""


def scalars(node: ScanNode | None) -> Iterator[ScanNode]:
    """Yield every scalar value node under ``node`` (keys excluded)."""
    if node is None:
        return
    if node.kind == "scalar":
        yield node
    for item in node.items:
        yield from scalars(item)
    for pair in node.entries:
        yield from scalars(pair.value)


def seq_items(node: ScanNode | None) -> tuple[ScanNode, ...]:
    """Return sequence items, or ``()``."""
    return node.items if node is not None and node.kind == "seq" else ()


def steps_of(node: ScanNode | None) -> tuple[ScanNode, ...]:
    """Return a job's ``steps`` or a composite action's ``runs.steps``."""
    direct = seq_items(child(node, "steps"))
    return direct or seq_items(child(child(node, "runs"), "steps"))


def local_target(uses: str) -> str:
    """Normalise a local ``uses: ./path`` reference to a repo path ("" if remote)."""
    if not uses.startswith("./"):
        return ""
    return uses[2:].rstrip("/")


def is_ai_step(step: ScanNode, actions: Mapping[str, AgentFile], depth: int = 0) -> bool:
    """True when a step invokes an AI agent or hands it model credentials."""
    uses = text_of(step, "uses").lower()
    if uses.startswith(_SPECTRA_ACTION) and text_of(child(step, "with"), "mode") == "ai-lint":
        return False
    if any(uses.startswith(prefix) for prefix in AI_ACTION_PREFIXES):
        return True
    if _AI_CLI.search(text_of(step, "run")):
        return True
    if any(AI_SECRET.search(s.scalar) for s in scalars(child(step, "with"))):
        return True
    if any(AI_SECRET.search(s.scalar) for s in scalars(child(step, "env"))):
        return True
    return _local_action_is_ai(text_of(step, "uses"), actions, depth)


def is_self_gated(step: ScanNode) -> bool:
    """True when the step's action checks write access itself and no input relaxes that."""
    if not text_of(step, "uses").lower().startswith(_SELF_GATED_ACTIONS):
        return False
    return not any(entry(child(step, "with"), key) for key in _ALLOW_INPUTS)


def _local_action_is_ai(uses: str, actions: Mapping[str, AgentFile], depth: int) -> bool:
    if not uses.startswith("./") or depth >= _MAX_RESOLVE_DEPTH:
        return False
    target = local_target(uses)
    prefix = f"{target}/" if target else ""  # ``uses: ./`` is the root action
    action = actions.get(f"{prefix}action.yml") or actions.get(f"{prefix}action.yaml")
    if action is None or action.tree is None:
        return False
    return any(is_ai_step(s, actions, depth + 1) for s in steps_of(action.tree))


__all__ = [
    "AI_ACTION_PREFIXES",
    "AI_SECRET",
    "child",
    "entry",
    "is_ai_step",
    "is_self_gated",
    "local_target",
    "scalars",
    "seq_items",
    "steps_of",
    "text_of",
]
