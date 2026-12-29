"""Entities for ``spectra ai-lint`` — deterministic AI-workflow checks.

Layer 1. Frozen Pydantic value objects only; no spectra imports.

The scanner reads GitHub Actions workflows, local composite actions and
agent instruction files (``AGENTS.md``, ``CLAUDE.md`` …) and reports
patterns where untrusted text can reach an AI agent that holds secrets.
It never executes anything it reads. See
``docs/plans/2026-12-14-security-extensions-spec.md``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from spectra.entities.enums import Severity

AgentFileKind = Literal["workflow", "action", "instructions"]
"""What an in-scope file is: a workflow, a composite action, or agent instructions."""

NodeKind = Literal["map", "seq", "scalar"]


class ScanNode(BaseModel, frozen=True):
    """A parsed YAML node that keeps its 1-based source line.

    ``yaml.safe_load`` drops positions, so the infrastructure parser builds
    this tree from ``yaml.compose`` instead. Exactly one of ``scalar``,
    ``entries`` or ``items`` is meaningful, chosen by ``kind``.
    """

    kind: NodeKind
    line: int
    scalar: str = ""
    entries: tuple[ScanEntry, ...] = ()
    items: tuple[ScanNode, ...] = ()


class ScanEntry(BaseModel, frozen=True):
    """One ``key: value`` pair of a mapping node."""

    key: str
    line: int
    value: ScanNode


class AgentFile(BaseModel, frozen=True):
    """An in-scope file as read from disk.

    Attributes:
        path: Repository-relative POSIX path.
        kind: What the file is.
        text: Decoded content ("" when unreadable).
        tree: Parsed YAML tree for workflows and actions, else ``None``.
        problem: Why the file could not be analysed ("" when it could).
            The scanner fails closed: a non-empty problem is a finding.
    """

    path: str
    kind: AgentFileKind
    text: str = ""
    tree: ScanNode | None = None
    problem: str = ""


class AgentFileBundle(BaseModel, frozen=True):
    """Everything the source adapter found under the scan root.

    Attributes:
        files: In-scope files, analysed or not.
        unanalysed: Known agent-config paths that are present but that this
            version has no rules for (reported so a clean result is never
            read as "all agent config is safe").
    """

    files: tuple[AgentFile, ...] = ()
    unanalysed: tuple[str, ...] = ()


class AgentScanFinding(BaseModel, frozen=True):
    """One rule hit. Every text field is already sanitised for display.

    ``waiver_signature`` hashes the path as it is on disk. Two files can look
    alike once sanitised, and a waiver must cover only the one that was signed.
    It stays out of serialised output.
    """

    rule_id: str
    severity: Severity
    title: str
    file_path: str
    line: int
    evidence: str
    recommendation: str
    reference: str
    waiver_signature: str = Field(default="", exclude=True)


class AgentScanReport(BaseModel, frozen=True):
    """Result of one scan.

    ``waived_count`` is how many findings a signed waiver removed. Only
    ``spectra analyze`` applies waivers, so it is 0 for ``spectra ai-lint``.
    """

    findings: tuple[AgentScanFinding, ...] = ()
    files_scanned: int = 0
    unanalysed: tuple[str, ...] = ()
    waived_count: int = 0


ScanNode.model_rebuild()

__all__ = [
    "AgentFile",
    "AgentFileBundle",
    "AgentFileKind",
    "AgentScanFinding",
    "AgentScanReport",
    "NodeKind",
    "ScanEntry",
    "ScanNode",
]
