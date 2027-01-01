"""What a cached result depends on, reduced to cache-key components.

Pure helpers, Layer 2. The rule they enforce: any input that can change a
result is part of the key it is cached under, so a changed input misses
instead of serving a stale answer. Versions that are fixed for a whole
process (prompts, schema, spectra) are bound by the composition root;
everything that varies per run is composed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import blake2b
from typing import TYPE_CHECKING

from spectra.entities.enums import AgentRole, Dimension
from spectra.entities.models import AgentRunConfig, BatchPrompt, Finding

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_UNREADABLE = "unreadable"


@dataclass(frozen=True)
class ReportInputs:
    """Every per-run input that shapes a finished report.

    Attributes:
        file_tree: Repository-relative paths in scope.
        file_hashes: Content hash per readable path. Paths missing here are
            ones the agents cannot read either (binary, oversized, symlink).
        quick: Whether CritiqueAgent is skipped.
        waived: Finding signatures suppressed by active waivers.
        expired: Finding signatures whose waivers have expired.
        protected_rules: Rules an ignore comment cannot hide.
        weights: Dimension weights the policy overrides.
    """

    file_tree: tuple[str, ...]
    file_hashes: Mapping[str, str]
    quick: bool = False
    waived: tuple[str, ...] = ()
    expired: tuple[str, ...] = ()
    protected_rules: tuple[str, ...] = ()
    weights: Mapping[Dimension, float] = field(default_factory=dict)


def report_signature(inputs: ReportInputs) -> str:
    """32-hex digest identifying the inputs of a full report."""
    parts = ["quick" if inputs.quick else "full"]
    for path in sorted(inputs.file_tree):
        parts += ["file", path, inputs.file_hashes.get(path, _UNREADABLE)]
    parts += [f"waived:{sig}" for sig in sorted(inputs.waived)]
    parts += [f"expired:{sig}" for sig in sorted(inputs.expired)]
    parts += [f"protected:{rule}" for rule in sorted(inputs.protected_rules)]
    parts += [f"weight:{dim}={weight}" for dim, weight in sorted(inputs.weights.items())]
    return _digest(parts, size=16)


def batch_signature(files: Iterable[tuple[str, str]]) -> str:
    """16-hex digest of a batch's ``(path, content hash)`` pairs."""
    return _digest([part for pair in sorted(files) for part in pair], size=8)


def prompt_signature(role: AgentRole, prompt: str) -> str:
    """16-hex digest for a batch that covers the whole repo, not named files."""
    return _digest([role, prompt], size=8)


def agent_config_version(config: AgentRunConfig) -> str:
    """Canonical ``model@effort`` string, plus the thinking budget when set."""
    base = f"{config.model}@{config.effort}"
    return base if config.task_budget_tokens is None else f"{base}@{config.task_budget_tokens}"


def agent_configs_version(configs: Mapping[AgentRole, AgentRunConfig]) -> str:
    """Canonical ``role=model@effort`` list covering every agent."""
    return ",".join(f"{role}={agent_config_version(configs[role])}" for role in sorted(configs))


def split_findings_by_batch(
    batches: list[BatchPrompt],
    findings: tuple[Finding, ...],
) -> dict[str, tuple[Finding, ...]] | None:
    """Assign each finding to the batches whose files it is located in.

    Every batch of a role shares one prompt, so an agent can report on a
    file from another batch. Storing that finding under the wrong batch
    would bring it back after its own file is fixed.

    Returns:
        ``{batch_id: findings}``, or ``None`` when a finding belongs to no
        batch. The caller must then skip the cache write, because a later
        all-hit run would silently lose that finding.
    """
    covered = {path for batch in batches for path in batch.file_paths}
    if any(f.location.file_path not in covered for f in findings):
        return None
    return {b.batch_id: tuple(f for f in findings if f.location.file_path in b.file_paths) for b in batches}


def _digest(parts: Iterable[str], *, size: int) -> str:
    """blake2b over NUL-terminated parts, so adjacent parts cannot run together."""
    digest = blake2b(digest_size=size)
    for part in parts:
        digest.update(part.encode("utf-8", "surrogatepass"))
        digest.update(b"\x00")
    return digest.hexdigest()


__all__ = [
    "ReportInputs",
    "agent_config_version",
    "agent_configs_version",
    "batch_signature",
    "prompt_signature",
    "report_signature",
    "split_findings_by_batch",
]
