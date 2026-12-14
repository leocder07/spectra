"""Which repository paths ``spectra ai-lint`` reads, and which it only reports.

Layer 2 — pure path classification, no I/O.

Scope is decided by path alone, never by ``.gitignore`` or
``.spectraignore``: a PR could otherwise add an ignore line and silence
the scanner in the same diff, while the agent still loads the file.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from spectra.entities.ai_lint import AgentFileKind

_INSTRUCTION_NAMES = frozenset(
    {
        "AGENTS.md",
        "CLAUDE.md",
        "CLAUDE.local.md",
        "GEMINI.md",
        ".cursorrules",
        ".windsurfrules",
        ".clinerules",
        "SKILL.md",
    }
)
_INSTRUCTION_GLOBS: tuple[str, ...] = (
    ".github/copilot-instructions.md",
    ".github/instructions/*.instructions.md",
    ".github/prompts/*.prompt.md",
    ".github/agents/*.md",
    ".cursor/rules/*",
    ".windsurf/rules/*",
    ".amazonq/rules/*",
    ".claude/commands/*.md",
    ".claude/agents/*.md",
)
_WORKFLOW_GLOBS: tuple[str, ...] = (".github/workflows/*.yml", ".github/workflows/*.yaml")
_ACTION_GLOBS: tuple[str, ...] = (
    "action.yml",
    "action.yaml",
    ".github/actions/*/action.yml",
    ".github/actions/*/action.yaml",
)
_UNANALYSED_GLOBS: tuple[str, ...] = (
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/hooks/*",
    ".claude-plugin/*",
    ".mcp.json",
    ".vscode/mcp.json",
    ".vscode/settings.json",
    ".vscode/tasks.json",
    ".cursor/mcp.json",
    ".cursor/hooks.json",
    ".cursor/environment.json",
    ".amazonq/mcp.json",
    ".gemini/settings.json",
    ".codex/config.toml",
    ".roo/mcp.json",
    ".continue/config.*",
    ".aider.conf.yml",
    ".devcontainer/devcontainer.json",
    "opencode.json",
)


def _matches(path: str, globs: tuple[str, ...]) -> bool:
    # fnmatch's "*" also crosses "/", so ".cursor/rules/*" covers nested rule files.
    return any(fnmatchcase(path, pattern) for pattern in globs)


def classify_path(path: str) -> AgentFileKind | None:
    """Return the kind of an in-scope file, or ``None`` when out of scope."""
    if _matches(path, _WORKFLOW_GLOBS):
        return "workflow"
    if _matches(path, _ACTION_GLOBS):
        return "action"
    if PurePosixPath(path).name in _INSTRUCTION_NAMES or _matches(path, _INSTRUCTION_GLOBS):
        return "instructions"
    return None


def unanalysed_label(path: str) -> str | None:
    """Label for a known agent-config path this version has no rules for, else ``None``.

    Files under a config directory (``.claude-plugin/*``) collapse to the
    directory so the report lists each location once.
    """
    for pattern in _UNANALYSED_GLOBS:
        if fnmatchcase(path, pattern):
            return pattern[:-1] if pattern.endswith("/*") else path
    return None


__all__ = ["classify_path", "unanalysed_label"]
