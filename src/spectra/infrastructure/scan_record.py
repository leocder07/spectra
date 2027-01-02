"""Builds the record of what a report was made from (Layer 4)."""

from __future__ import annotations

from functools import lru_cache
from hashlib import blake2b
from typing import TYPE_CHECKING

from spectra import __version__
from spectra.entities.scan_record import AgentRecord, CommitState, ScanRecord
from spectra.infrastructure.agents.critique_agent import _SYSTEM_PROMPT as _CRITIQUE_PROMPT
from spectra.infrastructure.agents.meta_prompter import _SYSTEM_PROMPT as _PLANNER_PROMPT
from spectra.infrastructure.agents.specialist_prompts import SPECIALIST_CONFIGS

if TYPE_CHECKING:
    from collections.abc import Mapping

    from spectra.entities.enums import AgentRole
    from spectra.entities.models import AgentRunConfig, AnalysisReport


def attach_scan_record(
    report: AnalysisReport,
    state: CommitState,
    configs: Mapping[AgentRole, AgentRunConfig] | None,
) -> AnalysisReport:
    """Return ``report`` with its scan record.

    Works for a report from the cache too: its key holds the file contents,
    the models, the effort levels and the Spectra version, so they equal those
    of this run. The commit does not have to be the one first scanned.
    """
    agents = tuple(_agent_record(role, configs[role]) for role in _roles(report)) if configs else ()
    record = ScanRecord(**state.model_dump(), spectra_version=__version__, agents=agents)
    return report.model_copy(update={"scan_record": record})


def _roles(report: AnalysisReport) -> tuple[AgentRole, ...]:
    """Return the agents whose answers are part of ``report``."""
    critique: tuple[AgentRole, ...] = ("critique",) if report.validation_status == "validated" else ()
    return ("meta_prompter", *report.agents_used, *critique)


def _agent_record(role: AgentRole, config: AgentRunConfig) -> AgentRecord:
    return AgentRecord(role=role, model=config.model, effort=config.effort, prompt_hash=_prompt_hashes()[role])


@lru_cache(maxsize=1)
def _prompt_hashes() -> dict[AgentRole, str]:
    """Digest of each agent's fixed instructions."""
    prompts: dict[AgentRole, str] = {role: spec[2] for role, spec in SPECIALIST_CONFIGS.items()}
    prompts |= {"meta_prompter": _PLANNER_PROMPT, "critique": _CRITIQUE_PROMPT}
    return {role: blake2b(text.encode("utf-8"), digest_size=16).hexdigest() for role, text in prompts.items()}


__all__ = ["attach_scan_record"]
