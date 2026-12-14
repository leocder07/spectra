"""Rule catalogue for ``spectra ai-lint``.

Layer 2 — constants only. Each rule has one fixed severity so a waiver
signature (``file||rule_id||severity``) stays stable, and an id that the
inline-pragma regex ``[A-Za-z0-9_-]+`` can match.
"""

from __future__ import annotations

from dataclasses import dataclass

from spectra.entities.enums import Severity


@dataclass(frozen=True)
class Rule:
    """Static metadata for one rule."""

    rule_id: str
    severity: Severity
    title: str
    recommendation: str
    reference: str


_POWNED = "https://aikido.dev/blog/promptpwnd-github-actions-ai-agents"
_GITINJECT = "https://arxiv.org/abs/2606.09935"
_GH_HARDENING = "https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions"

PR_HEAD_CHECKOUT = Rule(
    "ai-workflow-pr-head-checkout",
    "critical",
    "AI agent runs on a checkout of untrusted PR code with privileged trigger",
    "Do not check out the PR head under pull_request_target or workflow_run. Use the "
    "pull_request trigger with no secrets, or review the diff via the API without a checkout.",
    _GITINJECT,
)
PRIVILEGED_TRIGGER = Rule(
    "ai-workflow-privileged-trigger",
    "high",
    "AI agent runs on a privileged trigger reachable from forks",
    "pull_request_target and workflow_run run with secrets on fork input. Prefer pull_request, "
    "set permissions: {} at the job, and gate on author_association.",
    _GH_HARDENING,
)
EVENT_TEXT_IN_PROMPT = Rule(
    "ai-workflow-event-text-in-prompt",
    "high",
    "Attacker-controlled event text reaches an AI agent",
    "Issue, PR and comment titles and bodies are attacker-controlled. Do not interpolate them "
    "into prompts or the agent's env; let the agent read them as data with a read-only token.",
    _POWNED,
)
WILDCARD_USERS = Rule(
    "ai-workflow-wildcard-users",
    "high",
    "AI agent accepts requests from any GitHub user",
    "Remove the '*' allowlist so only users with write access can trigger the agent.",
    _POWNED,
)
AI_OUTPUT_TO_SHELL = Rule(
    "ai-workflow-ai-output-to-shell",
    "high",
    "AI agent output is interpolated into a shell command",
    "Model output can be steered by prompt injection. Pass it through an env var, quote it, and never execute it.",
    "https://trailofbits.com/skills/agentic-actions-auditor/",
)
UNGATED_COMMENT_TRIGGER = Rule(
    "ai-workflow-ungated-comment-trigger",
    "low",
    "AI agent runs on issue or comment events with no actor check in the workflow",
    "Add an if: on author_association (OWNER, MEMBER, COLLABORATOR) unless the action enforces "
    "write access itself, and keep the job token read-only.",
    _POWNED,
)
UNVERIFIED_REUSABLE = Rule(
    "ai-workflow-unverified-reusable",
    "low",
    "Remote reusable workflow receives AI credentials and could not be inspected",
    "Pin the reusable workflow to a commit SHA and pass only the secrets it needs instead of secrets: inherit.",
    _GH_HARDENING,
)
HIDDEN_UNICODE = Rule(
    "agent-files-hidden-unicode",
    "high",
    "Invisible Unicode characters in a file an AI agent reads",
    "Remove the characters. Invisible text can carry instructions a reviewer cannot see.",
    "https://pillar.security/blog/new-vulnerability-in-github-copilot-and-cursor-how-hackers-can-weaponize-code-agents",
)
UNREADABLE = Rule(
    "ai-lint-unreadable",
    "high",
    "In-scope agent or workflow file could not be analysed",
    "ai-lint fails closed: make the file a regular, valid UTF-8 file under 1 MB inside the "
    "repository so it can be checked.",
    "https://github.com/leocder07/spectra/blob/main/docs/ai-lint.md",
)

ALL_RULES: tuple[Rule, ...] = (
    PR_HEAD_CHECKOUT,
    PRIVILEGED_TRIGGER,
    EVENT_TEXT_IN_PROMPT,
    WILDCARD_USERS,
    AI_OUTPUT_TO_SHELL,
    UNGATED_COMMENT_TRIGGER,
    UNVERIFIED_REUSABLE,
    HIDDEN_UNICODE,
    UNREADABLE,
)

__all__ = [
    "AI_OUTPUT_TO_SHELL",
    "ALL_RULES",
    "EVENT_TEXT_IN_PROMPT",
    "HIDDEN_UNICODE",
    "PRIVILEGED_TRIGGER",
    "PR_HEAD_CHECKOUT",
    "UNGATED_COMMENT_TRIGGER",
    "UNREADABLE",
    "UNVERIFIED_REUSABLE",
    "WILDCARD_USERS",
    "Rule",
]
