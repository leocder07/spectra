"""What a report was made from: the commit and the agents (Layer 1)."""

from __future__ import annotations

from pydantic import BaseModel

from spectra.entities.enums import AgentRole


class CommitState(BaseModel, frozen=True):
    """The commit checked out when a scan started.

    Attributes:
        commit: Full hash of ``HEAD``, or ``None`` when git could not name it.
        files_match_commit: ``True`` when every scanned file is the committed
            one, none is missing and the agents were given that same text, ``False`` when something differs, and
            ``None`` when Spectra could not tell.
    """

    commit: str | None = None
    files_match_commit: bool | None = None


class AgentRecord(BaseModel, frozen=True):
    """The settings of one agent whose answer is part of the report.

    ``model`` and ``effort`` are plain text, so a new model is not a change of
    the report format. ``prompt_hash`` is a digest of the fixed instructions,
    without the repository content.
    """

    role: AgentRole
    model: str
    effort: str
    prompt_hash: str


class ScanRecord(CommitState, frozen=True):
    """What was scanned, and by what. The receipt covers it."""

    spectra_version: str
    agents: tuple[AgentRecord, ...] = ()


__all__ = ["AgentRecord", "CommitState", "ScanRecord"]
