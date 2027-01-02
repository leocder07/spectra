"""Pydantic frozen models for the Spectra domain.

All models use ``frozen=True`` to guarantee immutability across the
pipeline.  Constants define scoring thresholds shared by use-case and
infrastructure layers.

ADR references in this module: ADR-004 (frozen Pydantic models), ADR-011
(prompt-injection isolation — ``BatchPrompt.nonce``, ``rule_id`` sentinel,
``is_compromised``), ADR-013 (task budget — ``AgentRunConfig``). See
``docs/architecture/adr/`` and ``docs/glossary.md`` for the at-a-glance
ADR index.
"""

from __future__ import annotations

import bisect
import math
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import blake2b
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from spectra.entities.ai_lint import AgentScanReport
from spectra.entities.enums import (
    AgentRole,
    CostWindow,
    Dimension,
    Grade,
    SchemaVersion,
    Severity,
)
from spectra.entities.receipt import ScanReceipt
from spectra.entities.scan_record import ScanRecord

# ── Named Constants ────────────────────────────────────────────
PASSING_SCORE: float = 60.0
"""Minimum score (0-100) for a dimension to be considered passing."""

Classification = Literal["confidential", "public"]
"""Report classification — controls watermark, banner, and findings redaction.

``confidential`` (default) renders the full report with all findings,
code snippets, and file paths plus a CONFIDENTIAL watermark and DLP
meta tag. ``public`` strictly redacts every individual finding,
keeping only the overall grade, dimension scores, and findings counts —
suitable for sharing outside the organization. See capability #56.
"""

EXCELLENT_SCORE: float = 90.0
"""Threshold for an excellent dimension score."""

DEFAULT_DIMENSION_SCORE: float = 100.0
"""Score for a dimension whose agent ran and reported nothing. Failed agents are
left out of the grade instead. Must not be lower than any score with findings,
or fixing the last finding would lower the grade."""

MIN_CONFIDENCE: float = 0.7
"""Minimum confidence for a finding to be included in the report."""


class FileLocation(BaseModel, frozen=True):
    """Value object pinpointing a source code location.

    Attributes:
        file_path: Repository-relative path (e.g. ``src/main.py``).
        line_start: First line of the relevant span (1-based).
        line_end: Last line, or ``None`` for single-line locations.
    """

    file_path: str
    line_start: int
    line_end: int | None = None


INJECTION_RULE_ID = "SPEC-PROMPT-INJECTION-DETECTED"
"""``rule_id`` of the finding that marks a run compromised (ADR-011 §2)."""


class Finding(BaseModel, frozen=True):
    """Core domain entity — an immutable, dedupable analysis finding.

    Two findings are equal when they share the same file path, start
    line, and dimension, which prevents duplicate reports from
    overlapping agents.

    Attributes:
        id: Unique identifier (e.g. ``sec-001``).
        dimension: Analysis dimension that owns this finding.
        severity: Impact level from critical to info.
        title: Short human-readable summary.
        description: Detailed explanation with evidence.
        location: Source code location reference.
        recommendation: Actionable fix suggestion.
        agent_role: The agent that produced this finding.
        confidence: Agent confidence in the finding (0.0-1.0).
        validated_by_critique: Whether CritiqueAgent confirmed this.
        estimated_hours: Estimated remediation effort in hours.
    """

    id: str
    dimension: Dimension
    severity: Severity
    title: str
    description: str
    location: FileLocation
    recommendation: str
    agent_role: AgentRole
    confidence: float = Field(ge=0.0, le=1.0)
    validated_by_critique: bool = False
    estimated_hours: float = 0.0
    code_snippet: str = ""
    rule_id: str = ""
    """Name that policies, waivers and ignore comments match on. Specialists
    use ``rule_ids.SPECIALIST_RULE_IDS``; it is empty when no name fits.
    ``INJECTION_RULE_ID`` marks the run compromised (ADR-011 §2)."""

    def __hash__(self) -> int:
        """Hash by (file_path, line_start, dimension) for deduplication."""
        return hash((self.location.file_path, self.location.line_start, self.dimension))

    def __eq__(self, other: object) -> bool:
        """Equality by location + dimension to collapse duplicate reports."""
        if not isinstance(other, Finding):
            return False
        return (
            self.location.file_path == other.location.file_path
            and self.location.line_start == other.location.line_start
            and self.dimension == other.dimension
        )

    def is_critical(self) -> bool:
        """Return True if this finding has critical severity."""
        return self.severity == "critical"

    def is_actionable(self) -> bool:
        """Return True if severity is critical, high, or medium."""
        return self.severity in ("critical", "high", "medium")


class SecretFinding(BaseModel, frozen=True):
    """Pre-flight secret-scan match — distinct from a code-quality ``Finding``.

    Pre-flight secrets are detected before any LLM call so they never land in
    a prompt. They are surfaced as their own value object (not a ``Finding``)
    because they are owned by the workspace boundary, not by an analysis
    dimension, and they are the trigger for SPEC-011 abort behavior.

    Attributes:
        file_path: Repository-relative path of the file containing the secret.
        line: 1-based line number of the match.
        pattern_name: Stable identifier of the regex that matched
            (e.g. ``aws_access_key``, ``github_pat``, ``private_key``).
            Used for grouping in CLI output and tests; never the secret itself.
    """

    file_path: str
    line: int = Field(ge=1)
    pattern_name: str


class NotifierMessage(BaseModel, frozen=True):
    """Outbound notification payload — Layer 1 entity (#27 + #34).

    Provider-agnostic message that ``SlackWebhookAdapter`` and
    ``TeamsWebhookAdapter`` (Layer 4) render into Slack Block Kit JSON or
    Adaptive Card JSON respectively. Frozen so the same instance can be
    fanned out to multiple adapters without copy-on-share concerns.

    The four fields cover every outbound surface Spectra emits today:
    drift events (#27), per-finding alerts (#34), and the weekly digest.
    Renderers map ``severity`` to a default colour when ``color`` is
    ``None`` (e.g. critical → red, info → green).

    Attributes:
        title: Short headline (≤80 chars; longer titles get truncated by
            adapters but the entity itself does not enforce the cap).
        body_markdown: Markdown body. Slack and Teams both accept a
            subset of CommonMark; renderers strip unsupported syntax.
        severity: Maps to colour + emoji on supported channels.
        link_url: Optional report-deeplink button. Renderers attach as
            an action element.
        color: Optional explicit hex colour (``#RRGGBB``). When ``None``,
            renderers derive from severity.
    """

    title: str
    body_markdown: str
    severity: Severity
    link_url: str | None = None
    color: str | None = None


class DimensionScore(BaseModel, frozen=True):
    """Score for a single analysis dimension.

    Attributes:
        dimension: Which dimension this score represents.
        score: Numeric score from 0 to 100.
        grade: Letter grade derived from score.
        findings_count: Number of findings in this dimension.
        weight: Normalized weight used for overall score calculation.
    """

    dimension: Dimension
    score: float = Field(ge=0.0, le=100.0)
    grade: Grade
    findings_count: int
    weight: float

    def is_passing(self) -> bool:
        """Return True if score meets the passing threshold (60)."""
        return self.score >= PASSING_SCORE

    def is_excellent(self) -> bool:
        """Return True if score meets the excellent threshold (90)."""
        return self.score >= EXCELLENT_SCORE


class ScoreCard(BaseModel, frozen=True):
    """Aggregate scores across all analysis dimensions.

    Attributes:
        overall_score: Weighted average of all dimension scores.
        overall_grade: Letter grade for the overall score.
        dimensions: Per-dimension breakdown.
        total_findings: Sum of findings across all dimensions.
    """

    overall_score: float = Field(ge=0.0, le=100.0)
    overall_grade: Grade
    dimensions: tuple[DimensionScore, ...]
    total_findings: int

    def worst_dimension(self) -> DimensionScore | None:
        """Return the dimension with the lowest score, or None if empty."""
        if not self.dimensions:
            return None
        return min(self.dimensions, key=lambda d: d.score)

    def best_dimension(self) -> DimensionScore | None:
        """Return the dimension with the highest score, or None if empty."""
        if not self.dimensions:
            return None
        return max(self.dimensions, key=lambda d: d.score)

    def grade_for(self, dimension: Dimension) -> Grade | None:
        """Look up the letter grade for a specific dimension.

        Args:
            dimension: The dimension to query.

        Returns:
            The grade if found, otherwise None.
        """
        for d in self.dimensions:
            if d.dimension == dimension:
                return d.grade
        return None


class CacheUsage(BaseModel, frozen=True):
    """Anthropic prompt-cache token accounting for a single LLM call (ADR-024).

    Anthropic returns two cache-related counters in the response usage block:

    - ``creation_tokens``: Input tokens billed at 1.25x to write a fresh
      cache entry on the server (paid once per entry per TTL window).
    - ``read_tokens``: Input tokens served from a previously-written cache
      entry. Billed at 0.10x — the 90% saving the ADR is built around.

    Both default to 0 — adapters that do not use prompt caching emit
    zero-valued instances so downstream code never special-cases.
    """

    creation_tokens: int = Field(default=0, ge=0)
    read_tokens: int = Field(default=0, ge=0)


# ── Batch API (ADR-024 part B) ────────────────────────────────


class BatchRequestItem(BaseModel, frozen=True):
    """One submission in an Anthropic Batch API job (ADR-024 part B).

    A ``custom_id`` is the caller's stable handle for the request — the
    Batch API echoes it back in every result so callers can reassemble
    responses in the original submission order. Requests are otherwise
    identical to the sync ``analyze`` call shape: a system prompt plus
    a single user prompt, executed against ``model`` with the same
    ``max_tokens`` and ``effort`` knobs the LLMGateway already exposes.
    """

    custom_id: str = Field(min_length=1)
    system_prompt: str
    user_prompt: str
    model: str
    max_tokens: int = Field(gt=0)
    effort: str | None = None
    cache_breakpoint_index: int | None = None


class BatchHandle(BaseModel, frozen=True):
    """Server-side identifier for a submitted Batch API job.

    Returned by ``BatchSubmitterPort.submit`` and round-tripped to
    ``poll`` until the batch reports ``ended``. ``submitted_at`` is
    captured client-side so callers can compute their own deadline; the
    Anthropic 24h SLA starts at server-side creation time, which differs
    by network latency only.
    """

    batch_id: str = Field(min_length=1)
    submitted_at: datetime
    request_count: int = Field(ge=0)


class BatchResultItem(BaseModel, frozen=True):
    """A single result in a completed batch.

    ``text`` is the concatenated text from all ``type="text"`` content
    blocks, identical to what the sync ``analyze`` returns. ``cache_usage``
    captures the same prompt-cache token counters the streaming adapter
    surfaces, so the orchestrator can attribute Batch + cache savings on
    a per-request basis. ``error`` is non-empty when Anthropic processed
    the slot as an error — the rest of the batch still succeeds.
    """

    custom_id: str
    text: str = ""
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_usage: CacheUsage = CacheUsage()
    error: str = ""

    def succeeded(self) -> bool:
        """Return True when the slot completed without error."""
        return not self.error


class BatchResult(BaseModel, frozen=True):
    """Outcome of polling a completed batch.

    ``items`` is ordered by the original submission order (callers do
    not need to re-sort). ``processing_status`` mirrors the Anthropic
    enum and is the source of truth for "are we done yet?" — only
    ``ended`` is terminal; everything else means "poll again".
    """

    handle: BatchHandle
    processing_status: Literal["in_progress", "canceling", "ended"]
    items: tuple[BatchResultItem, ...] = ()

    def is_complete(self) -> bool:
        """Return True when the batch has reached its terminal state."""
        return self.processing_status == "ended"


class AgentOutput(BaseModel, frozen=True):
    """Validated output from a single agent run.

    Attributes:
        agent_role: Which agent produced this output.
        findings: Validated findings extracted from the LLM response.
        tokens_used: Total tokens consumed (input + output).
        duration_seconds: Wall-clock time for the LLM call.
        raw_response: Unprocessed LLM response text.
        dimension_score: Optional LLM-assigned holistic score (0-100).
        cache_usage: Anthropic prompt-cache token accounting (ADR-024).
            Defaults to a zero-valued instance for adapters that do not
            participate in prompt caching.
    """

    agent_role: AgentRole
    findings: tuple[Finding, ...]
    tokens_used: int
    duration_seconds: float
    raw_response: str
    dimension_score: float | None = None
    cache_usage: CacheUsage = CacheUsage()


class AgentContext(BaseModel, frozen=True):
    """Input context passed to an agent for analysis.

    Attributes:
        agent_role: Target agent role.
        system_prompt: System prompt defining agent behavior.
        user_prompt: User prompt with repository data.
        model: Anthropic model identifier.
        max_tokens: Maximum tokens for the response.
    """

    agent_role: AgentRole
    system_prompt: str
    user_prompt: str
    model: str
    max_tokens: int


ValidationStatus = Literal[
    "validated",
    "non-validated:critique-skipped",
    "non-validated:quick-mode",
]
"""Q2 #20: trust-stamp on the report.

- ``validated``: full pipeline ran, CritiqueAgent confirmed every finding.
- ``non-validated:quick-mode``: caller passed ``--quick``; critique never ran.
- ``non-validated:critique-skipped``: critique was skipped for another
  reason (e.g. ``--no-critique``, degraded run that bypassed critique).

The HTML banner, JSON top-level field, and SARIF
``runs[0].properties.validation_status`` all surface the same string so
SAST consumers know whether the adversarial input check ran."""


class CostLimitStop(BaseModel, frozen=True):
    """A cost cap stopped the run before every agent had its turn.

    Attributes:
        window: Which cap: ``"run"`` (``--max-cost-usd``) or ``"hour"``
            (``--max-cost-per-hour``).
        spent_usd: Estimated spend in that window when the report was built.
        limit_usd: The cap.
        skipped_agents: Agents that did not run because of it.
    """

    window: CostWindow
    spent_usd: float
    limit_usd: float
    skipped_agents: tuple[AgentRole, ...]


class AnalysisReport(BaseModel, frozen=True):
    """Final report combining all agent results.

    Attributes:
        repo_url: URL of the analyzed repository.
        repo_name: Short name derived from the URL.
        score_card: Aggregate scores across all dimensions.
        findings: Deduplicated, validated findings.
        analysis_duration_seconds: Total pipeline wall-clock time.
        total_tokens_used: Sum of tokens across all agents.
        total_cost_usd: Estimated API cost in USD.
        agents_used: Roles of agents that contributed.
        is_degraded: True if 2+ agents failed, or a cost cap left a
            specialist out.
        degraded_dimensions: Dimensions missing due to agent failure.
        cross_cutting_insights: CritiqueAgent cross-dimension notes.
        hallucination_removed_count: Findings removed by path validation.
        validation_status: Q2 #20 trust stamp — see ``ValidationStatus``.
    """

    repo_url: str
    repo_name: str
    score_card: ScoreCard
    findings: tuple[Finding, ...]
    analysis_duration_seconds: float
    total_tokens_used: int
    total_cost_usd: float
    cost_saved_usd: float = 0.0
    """ADR-024: USD saved (vs. no-cache baseline) on this scan via Anthropic
    prompt caching and/or Batch API. Defaults to 0.0 for legacy reports
    and adapters that do not participate in either primitive."""
    agents_used: tuple[AgentRole, ...]
    is_degraded: bool = False
    degraded_dimensions: tuple[Dimension, ...] = ()
    cross_cutting_insights: tuple[str, ...] = ()
    hallucination_removed_count: int = 0
    is_compromised: bool = False
    """ADR-011 §2: True when the CritiqueAgent detected a prompt-injection
    attempt and emitted a ``SPEC-PROMPT-INJECTION-DETECTED`` finding.
    The report renderer surfaces a banner; public-mode reports refuse to
    publish a grade for compromised runs."""
    validation_status: ValidationStatus = "validated"

    receipt: ScanReceipt | None = None
    """Roadmap #57: tamper-evident Ed25519 signature over the score card.
    Embedded in JSON output and surfaced as a verification command in HTML.
    ``None`` when the receipt signer was unavailable (degrade, never fail)."""

    classification: Classification = "confidential"
    """Capability #56: ``confidential`` (default, full findings + watermark
    + DLP meta tag) or ``public`` (strictly redacted summary suitable for
    sharing). Render pipelines pick the template, emit the file suffix,
    and choose the watermark + banner text from this single field."""

    waived_finding_count: int = 0
    """#18: count of findings suppressed by validated waivers + inline pragmas."""
    expired_waiver_count: int = 0
    """#18: count of expired waivers found in ``.spectra-waivers.yml`` —
    surfaced so the team rotates them before they're needed again."""

    ai_lint: AgentScanReport | None = None
    """Deterministic AI-workflow findings, kept apart from ``findings`` so
    they never reach the score, the policy gate, the CritiqueAgent or
    history. ``None`` means the check did not run, not that it was clean."""

    cost_stop: CostLimitStop | None = None
    """SPEC-014: set when a cost cap left agents out, so the report is
    partial. ``None`` means no cap got in the way."""

    scan_record: ScanRecord | None = None
    """The commit and the agent settings behind this report. Added after the
    cache, so a cached report names the commit of the current run."""

    def critical_finding_count(self) -> int:
        """Return the number of findings with critical severity."""
        return sum(1 for f in self.findings if f.is_critical())


def alert_key(finding: Finding) -> str:
    """Name ``finding`` across scans, without its text: ``dimension.issue.title``.

    ``issue`` is a hash of the file and the rule, which stay the same while a
    model words the title anew. Line numbers are left out because they move
    with every edit.
    """
    title = finding.title.strip().lower()
    issue = _short_hash(f"{finding.location.file_path}\0{finding.rule_id or title}")
    return f"{finding.dimension}.{issue}.{_short_hash(title)}"


def _short_hash(text: str) -> str:
    return blake2b(text.encode("utf-8", "replace"), digest_size=8).hexdigest()


class ReportSummary(BaseModel, frozen=True):
    """Per-scan summary persisted in the history store (ADR-022 §1, #25).

    Carries enough to power every trend / portfolio / drift query without
    re-loading the full report. The privacy boundary from ADR-018 extends
    here: NO findings, NO code excerpts, NO PII. We keep grade aggregates
    and counts only — the full report stays in object storage.

    Two summaries are equal when every persisted field matches. The entity
    is frozen so multiple workers can share one instance safely.

    Attributes:
        scan_id: Stable per-run identifier (UUID-shaped string is fine;
            we never validate the format here so callers can pick UUIDv4
            or UUIDv7 without a schema bump).
        repo_signature: 32-hex ``repo_identity`` of the repo URL or path.
        repo_url: The HTTPS URL or local path the user passed.
        repo_name: Friendly short name (last URL segment).
        timestamp: UTC timestamp the scan completed.
        overall_score: Top-level scorecard score (0-100).
        overall_grade: Letter grade derived from ``overall_score``.
        score_card: Full ScoreCard (grade + per-dimension breakdown).
        total_findings: Sum of findings across every dimension.
        finding_count_by_severity: ``{severity: count}`` aggregate.
        finding_count_by_dimension: ``{dimension: count}`` aggregate.
        model_versions: Composite of all model IDs at scan time.
        prompt_versions: blake2b of every prompt that affected the run.
        spectra_version: ``spectra.__version__`` at scan time.
        is_degraded: True when the original run was flagged degraded.
        validation_status: Trust stamp (validated / quick-mode / etc).
        duration_seconds: Wall-clock pipeline duration.
        cost_usd: Estimated USD cost.
        alert_keys: One ``alert_key`` per critical or high finding, so the next scan
            only alerts about new ones. ``None`` in rows from v0.9.7 and
            earlier.
    """

    model_config = ConfigDict(frozen=True, protected_namespaces=())

    scan_id: str
    repo_signature: str
    repo_url: str
    repo_name: str
    timestamp: datetime
    overall_score: float = Field(ge=0.0, le=100.0)
    overall_grade: Grade
    score_card: ScoreCard
    total_findings: int = Field(ge=0)
    finding_count_by_severity: dict[Severity, int] = Field(default_factory=dict)
    finding_count_by_dimension: dict[Dimension, int] = Field(default_factory=dict)
    model_versions: str
    prompt_versions: str
    spectra_version: str
    is_degraded: bool = False
    validation_status: ValidationStatus = "validated"
    duration_seconds: float = Field(ge=0.0)
    cost_usd: float = Field(ge=0.0)
    alert_keys: tuple[str, ...] | None = None

    @classmethod
    def from_report(
        cls,
        *,
        report: AnalysisReport,
        scan_id: str,
        repo_signature: str,
        timestamp: datetime,
        model_versions: str,
        prompt_versions: str,
        spectra_version: str,
    ) -> ReportSummary:
        """Build a summary from an ``AnalysisReport`` plus scan-time metadata.

        Drops every Finding field, every code excerpt, and every cross-cutting
        insight. Aggregates severity + dimension counts in a single pass.

        Args:
            report: Completed analysis report.
            scan_id: Per-run identifier minted by the composition root.
            repo_signature: ``repo_identity`` of the scanned URL or path.
            timestamp: UTC scan completion time.
            model_versions: Composite model id string for this run.
            prompt_versions: Composite prompt digest for this run.
            spectra_version: ``spectra.__version__`` at scan time.
        """
        sev_counts: dict[Severity, int] = {}
        dim_counts: dict[Dimension, int] = {}
        for finding in report.findings:
            sev_counts[finding.severity] = sev_counts.get(finding.severity, 0) + 1
            dim_counts[finding.dimension] = dim_counts.get(finding.dimension, 0) + 1
        return cls(
            scan_id=scan_id,
            repo_signature=repo_signature,
            repo_url=report.repo_url,
            repo_name=report.repo_name,
            timestamp=timestamp,
            overall_score=report.score_card.overall_score,
            overall_grade=report.score_card.overall_grade,
            score_card=report.score_card,
            total_findings=len(report.findings),
            finding_count_by_severity=sev_counts,
            finding_count_by_dimension=dim_counts,
            model_versions=model_versions,
            prompt_versions=prompt_versions,
            spectra_version=spectra_version,
            is_degraded=report.is_degraded,
            validation_status=report.validation_status,
            duration_seconds=report.analysis_duration_seconds,
            cost_usd=report.total_cost_usd,
            alert_keys=tuple(sorted(alert_key(f) for f in report.findings if f.severity in ("critical", "high"))),
        )


class Codebase(BaseModel, frozen=True):
    """Representation of a cloned repository on disk.

    Attributes:
        repo_url: Original remote URL.
        repo_name: Short name (last path segment).
        local_path: Absolute path to the clone directory.
        file_tree: Sorted list of repository-relative file paths.
    """

    repo_url: str
    repo_name: str
    local_path: str
    file_tree: tuple[str, ...]

    def file_count(self) -> int:
        """Return the total number of files in the repository."""
        return len(self.file_tree)


class AnalysisRequest(BaseModel, frozen=True):
    """User-initiated analysis request.

    Attributes:
        repo_url: Git HTTPS URL to analyze.
        quick: Skip CritiqueAgent when True.
        output_format: Report format (``rich``, ``html``, or ``json``).
    """

    repo_url: str
    quick: bool = False
    output_format: str = "rich"


class TokenBudget(BaseModel, frozen=True):
    """Token allocation across pipeline stages.

    The total budget is split between MetaPrompter (planning),
    the 6 specialist agents, CritiqueAgent, and a safety buffer.

    Attributes:
        total: Maximum tokens for the entire pipeline.
        meta_prompter: Tokens reserved for planning.
        specialists_pool: Shared pool for all 6 specialists.
        critique_reserved: Tokens reserved for CritiqueAgent.
        buffer: Safety margin to avoid overruns.
    """

    total: int = 800_000
    meta_prompter: int = 5_000
    specialists_pool: int = 500_000
    critique_reserved: int = 200_000
    buffer: int = 95_000

    def has_remaining(self, used: int) -> bool:
        """Return True if tokens remain in the budget.

        Args:
            used: Tokens consumed so far.
        """
        return used < self.total

    def remaining(self, used: int) -> int:
        """Return tokens remaining, clamped to zero.

        Args:
            used: Tokens consumed so far.
        """
        return max(0, self.total - used)


class CacheEntry(BaseModel, frozen=True):
    """One cached row: findings for a (file_hash, dimension) pair.

    The composite cache key — ``(file_hash, dimension, model_version,
    prompt_version, schema_version)`` — guarantees that any change to
    file contents, model identity, prompt text, or schema shape misses
    the cache and triggers re-analysis. Entries are written by
    ``put_findings`` and never mutated.

    Attributes:
        file_hash: blake2b digest (16 bytes → 32 hex chars) of file bytes.
        file_path: Repo-relative path captured at write time.
        dimension: Analysis dimension this row belongs to.
        findings: Validated findings produced for this file + dimension.
        model_version: LLM model identifier (e.g. ``claude-opus-4-7``).
        prompt_version: Per-dimension prompt version tag.
        spectra_version: ``spectra.__version__`` at write time.
        schema_version: ``Finding`` schema version (see ``SchemaVersion``).
        computed_at: UTC timestamp of the original analysis.
    """

    model_config = ConfigDict(frozen=True, protected_namespaces=())

    file_hash: str
    file_path: str
    dimension: Dimension
    findings: tuple[Finding, ...]
    model_version: str
    prompt_version: str
    spectra_version: str
    schema_version: SchemaVersion
    computed_at: datetime


class CacheSecret(BaseModel, frozen=True):
    """Per-user 32-byte HMAC key bound to the cache adapter.

    Wraps the random secret returned by ``SecretBackend``. Construction
    enforces the 32-byte length contract — any other length is rejected
    so a misconfigured backend cannot silently weaken the MAC strength.
    The secret is never serialized to disk or surfaced in error messages;
    the wrapping entity exists to keep the use-case layer free of raw
    ``bytes`` plumbing.

    Attributes:
        value: 32 random bytes from ``secrets.token_bytes(32)``.
    """

    model_config = ConfigDict(frozen=True)

    value: bytes = Field(min_length=32, max_length=32)


class CacheStats(BaseModel, frozen=True):
    """Aggregate cache metrics surfaced by ``CachePort.stats``.

    Attributes:
        total_entries: Rows of saved results in all three caches.
        total_repos: Distinct ``repo_signature`` values present.
        db_size_bytes: On-disk size of ``cache.db``.
        hit_rate_last_100: Rolling cache hit rate over the last 100 lookups.
        oldest_entry_at: Earliest ``computed_at`` across all rows.
        full_report_entries: Phase 2 ``full_report_cache`` row count.
        batch_entries: Phase 3 ``findings_batches`` row count.
        hit_log_entries: Telemetry ``hit_log`` row count.
        hit_rate_by_dimension: Rolling per-dimension hit rate (last 100 lookups
            per dimension). Empty for dimensions with no logged lookups.
        most_recent_activity_at: Most recent ``computed_at`` across all
            cache rows; ``None`` for an empty cache.
    """

    model_config = ConfigDict(frozen=True)

    total_entries: int
    total_repos: int
    db_size_bytes: int
    hit_rate_last_100: float = Field(ge=0.0, le=1.0)
    oldest_entry_at: datetime | None = None
    full_report_entries: int = 0
    batch_entries: int = 0
    hit_log_entries: int = 0
    hit_rate_by_dimension: dict[Dimension, float] = Field(default_factory=dict)
    most_recent_activity_at: datetime | None = None


class BatchPrompt(BaseModel, frozen=True):
    """Per-``focus_area`` analysis batch — Phase 3 cache unit.

    Each ``BatchPrompt`` represents one specialist call: the prompt text
    that will be sent to the LLM, the files it covers, and the
    deterministic ``batch_id`` (``blake2b`` of sorted paths + file hashes) used
    as the cache key. Tuples preserve immutability so the value object
    remains hashable and safe to share across asyncio tasks.

    Attributes:
        batch_id: ``blake2b(sorted((path, file_hash)))`` hex digest.
        file_paths: Repo-relative paths covered by this batch.
        file_hashes: Per-file blake2b digests, same order as ``file_paths``.
        prompt_text: Fully composed user prompt for the specialist call.
        nonce: Per-batch random token (``secrets.token_urlsafe(16)``) used
            to fence analyzed file content in the specialist user prompt.
            ADR-011 §1: the nonce is unguessable per call so an attacker
            cannot pre-craft a closing fence inside their own source. The
            nonce is intentionally NOT part of any cache ``prompt_version``
            key so caching survives across runs.
    """

    batch_id: str
    file_paths: tuple[str, ...]
    file_hashes: tuple[str, ...]
    prompt_text: str
    nonce: str = Field(default_factory=lambda: secrets.token_urlsafe(16))


class BatchCacheKey(BaseModel, frozen=True):
    """Composite key for the per-batch findings cache (Phase 3).

    A row in ``findings_cache`` is reused only when every component
    matches. Bumping any of model, prompt, schema, or spectra version
    naturally misses the cache without touching disk — invalidation
    is implicit, not policy.

    Attributes:
        batch_id: Deterministic batch identifier (see ``BatchPrompt``).
        dimension: Analysis dimension that produced the findings.
        model_version: Bound model versions plus this specialist's
            ``model@effort``.
        prompt_version: ``blake2b`` of ``specialist_prompt + shared + critique``.
        schema_version: ``Finding`` schema version literal.
        spectra_version: ``spectra.__version__`` at lookup time.
    """

    model_config = ConfigDict(frozen=True, protected_namespaces=())

    batch_id: str
    dimension: Dimension
    model_version: str
    prompt_version: str
    schema_version: str
    spectra_version: str


class RepoCacheKey(BaseModel, frozen=True):
    """Composite key for the repo-level full-report cache (Phase 2).

    Bundles every signal that must invalidate a cached ``AnalysisReport``
    when it changes. Two ``RepoCacheKey`` instances compare equal iff all
    five fields match, so a model bump, prompt edit, schema change, or
    spectra version update naturally misses the cache and forces a rerun.

    Attributes:
        repo_signature: ``<path-only repo signature>:<digest>``, where the
            digest covers file contents, quick mode and waivers.
        spectra_version: ``spectra.__version__`` at write time.
        model_versions: Bound model versions plus every agent's resolved
            ``role=model@effort``.
        prompt_versions: blake2b digest of the shared guidance + each
            specialist prompt + the critique system prompt.
        schema_version: ``Finding`` schema version literal.
    """

    model_config = ConfigDict(frozen=True, protected_namespaces=())

    repo_signature: str
    spectra_version: str
    model_versions: str
    prompt_versions: str
    schema_version: str  # plain str — matches the TEXT column in cache.db


_GRADE_THRESHOLDS = [57, 60, 63, 67, 70, 73, 77, 80, 83, 87, 90, 95]
_GRADE_LABELS: list[Grade] = [
    "F",
    "D-",
    "D",
    "D+",
    "C-",
    "C",
    "C+",
    "B-",
    "B",
    "B+",
    "A-",
    "A",
    "A+",
]


def score_to_grade(score: float) -> Grade:
    """Map a numeric score (0-100) to a letter grade.

    Args:
        score: Numeric score between 0 and 100.

    Returns:
        Letter grade from ``A+`` (95-100) down to ``F`` (0-56).
    """
    idx = bisect.bisect_right(_GRADE_THRESHOLDS, score)
    return _GRADE_LABELS[idx]


# ── Per-Agent Run Configuration ───────────────────────────────

LLMProvider = Literal["anthropic", "openai"]
"""LLM backends accepted by Spectra's --provider flag."""

AnthropicModelId = Literal[
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
]
"""Anthropic model identifiers (``--provider anthropic``, the default)."""

OpenAIModelId = Literal["gpt-6.3-astra"]
"""OpenAI model identifiers (``--provider openai``)."""

ModelId = Literal[AnthropicModelId, OpenAIModelId]
"""Every model identifier accepted by Spectra's --model flag."""

EffortLevel = Literal["low", "medium", "high", "xhigh", "max"]
"""Reasoning effort levels accepted by Spectra's --effort flag."""

_ANTHROPIC_MODELS: frozenset[str] = frozenset(get_args(AnthropicModelId))
_OPENAI_MODELS: frozenset[str] = frozenset(get_args(OpenAIModelId))

# Models that accept each restricted effort level. ``xhigh`` arrived with
# Opus 4.7, so Opus 4.6 takes ``max`` but not ``xhigh``. GPT-6.3 Astra
# takes both.
_RESTRICTED_EFFORTS: dict[str, frozenset[str]] = {
    "xhigh": frozenset({"claude-opus-4-7", "gpt-6.3-astra"}),
    "max": frozenset({"claude-opus-4-7", "claude-opus-4-6", "gpt-6.3-astra"}),
}


def supports_effort(model: str, effort: str) -> bool:
    """Return whether Spectra accepts ``effort`` on ``model``."""
    allowed = _RESTRICTED_EFFORTS.get(effort)
    return allowed is None or model in allowed


def provider_for_model(model: str) -> LLMProvider:
    """Return the provider that serves ``model``.

    Raises:
        ValueError: If ``model`` is not a known Spectra model id.
    """
    if model in _ANTHROPIC_MODELS:
        return "anthropic"
    if model in _OPENAI_MODELS:
        return "openai"
    msg = f"unknown model {model!r}"
    raise ValueError(msg)


class AgentRunConfig(BaseModel, frozen=True):
    """Per-agent runtime configuration: model + effort + optional task budget.

    Frozen so the resolved configs can be shared across asyncio tasks
    without risk of mutation. The ``model``/``effort`` validation rejects
    unknown models, unknown effort levels, and the restricted effort
    levels (``xhigh``, ``max``) on models that do not support them.

    Attributes:
        model: Model id (one of ``ModelId``).
        effort: Reasoning effort level (one of ``EffortLevel``).
        task_budget_tokens: Adaptive-thinking budget in tokens; only
            populated for the CritiqueAgent on the Anthropic provider.
    """

    model_config = ConfigDict(frozen=True, protected_namespaces=())

    model: ModelId
    effort: EffortLevel
    task_budget_tokens: int | None = None

    @model_validator(mode="after")
    def _validate_effort_for_model(self) -> AgentRunConfig:
        """Reject ``xhigh``/``max`` effort on models that lack it."""
        if not supports_effort(self.model, self.effort):
            msg = (
                f"model={self.model!r} does not support effort={self.effort!r}. "
                f"Models that do: {sorted(_RESTRICTED_EFFORTS[self.effort])}."
            )
            raise ValueError(msg)
        return self


_DEFAULT_AGENT_CONFIGS: dict[AgentRole, AgentRunConfig] = {
    "meta_prompter": AgentRunConfig(model="claude-opus-4-7", effort="medium"),
    "architecture": AgentRunConfig(model="claude-opus-4-7", effort="xhigh"),
    "security": AgentRunConfig(model="claude-opus-4-7", effort="xhigh"),
    "quality": AgentRunConfig(model="claude-opus-4-7", effort="xhigh"),
    "documentation": AgentRunConfig(model="claude-opus-4-7", effort="xhigh"),
    "dependency": AgentRunConfig(model="claude-opus-4-7", effort="xhigh"),
    "performance": AgentRunConfig(model="claude-opus-4-7", effort="xhigh"),
    "critique": AgentRunConfig(
        model="claude-opus-4-7",
        effort="high",
        task_budget_tokens=80_000,
    ),
}
"""Hardcoded defaults — every agent's model + effort prior to PR #31."""

_DEFAULT_OPENAI_AGENT_CONFIGS: dict[AgentRole, AgentRunConfig] = {
    role: AgentRunConfig(model="gpt-6.3-astra", effort=cfg.effort) for role, cfg in _DEFAULT_AGENT_CONFIGS.items()
}
"""``--provider openai`` defaults: same effort per role, GPT-6.3 Astra model.

The CritiqueAgent's ``task_budget_tokens`` is dropped: it is an Anthropic
beta feature with no OpenAI equivalent.
"""

DEFAULT_AGENT_CONFIGS_BY_PROVIDER: dict[LLMProvider, dict[AgentRole, AgentRunConfig]] = {
    "anthropic": _DEFAULT_AGENT_CONFIGS,
    "openai": _DEFAULT_OPENAI_AGENT_CONFIGS,
}
"""Per-provider default agent configs; the resolver picks one map per run."""


# ── Cost Estimation ───────────────────────────────────────────

# Per-1K-token pricing (USD)
_OPUS_INPUT_PER_1K: float = 0.005
_OPUS_OUTPUT_PER_1K: float = 0.025
_SONNET_INPUT_PER_1K: float = 0.003
_SONNET_OUTPUT_PER_1K: float = 0.015

# Without input/output split, use weighted average per 1K tokens.
# Assumes ~70% input / 30% output ratio.
_OPUS_AVG_PER_1K: float = 0.7 * _OPUS_INPUT_PER_1K + 0.3 * _OPUS_OUTPUT_PER_1K
_SONNET_AVG_PER_1K: float = 0.7 * _SONNET_INPUT_PER_1K + 0.3 * _SONNET_OUTPUT_PER_1K

_MODEL_COST: dict[AgentRole, float] = {
    "meta_prompter": _OPUS_AVG_PER_1K,  # Opus 4.7, effort=medium
    "architecture": _OPUS_AVG_PER_1K,
    "security": _OPUS_AVG_PER_1K,
    "quality": _OPUS_AVG_PER_1K,
    "documentation": _OPUS_AVG_PER_1K,
    "dependency": _OPUS_AVG_PER_1K,
    "performance": _OPUS_AVG_PER_1K,
    "critique": _OPUS_AVG_PER_1K,  # Opus 4.7, adaptive thinking + task_budget
}


def estimate_cost(outputs: tuple[AgentOutput, ...]) -> float:
    """Estimate total USD cost from agent outputs.

    Uses per-1K-token pricing with a 70/30 input/output ratio
    assumption. Sonnet is used for MetaPrompter; Opus for all others.

    Args:
        outputs: Completed agent outputs with token counts.

    Returns:
        Estimated cost in USD, rounded to 4 decimal places.
    """
    total = 0.0
    for out in outputs:
        rate = _MODEL_COST.get(out.agent_role, _OPUS_AVG_PER_1K)
        total += (out.tokens_used / 1000.0) * rate
    return round(total, 4)


# Anthropic prompt-cache pricing multipliers vs. base input rate (ADR-024).
# A cache READ is billed at 10% of the standard input rate; a cache WRITE
# is billed at 125%. The savings vs. the no-cache baseline therefore are:
#   savings = (read_tokens * 0.90 - creation_tokens * 0.25) * input_rate
# This is why the 90% headline number is "per cached token READ" — the
# first-write premium recovers itself the second time the prefix is reused.
_CACHE_READ_DISCOUNT: float = 0.90
_CACHE_WRITE_PREMIUM: float = 0.25


def estimate_cache_savings(outputs: tuple[AgentOutput, ...]) -> float:
    """Estimate USD saved (vs. no-cache baseline) from prompt-cache reads.

    Computes the dollar delta between what Anthropic billed and what the
    same workload would cost without prompt caching. Positive values mean
    cache reads dominated; negative values mean we paid the write premium
    on a prefix that was never re-read (cache miss in the second-call sense).

    Args:
        outputs: Completed agent outputs with cache token counts.

    Returns:
        Estimated USD saved, rounded to 4 decimal places. Always uses the
        Opus input rate — Spectra runs Opus 4.7 for every cached call.
    """
    saved = 0.0
    for out in outputs:
        usage = out.cache_usage
        saved += (usage.read_tokens * _CACHE_READ_DISCOUNT - usage.creation_tokens * _CACHE_WRITE_PREMIUM) * (
            _OPUS_INPUT_PER_1K / 1000.0
        )
    return round(saved, 4)


# ── Policy + Waiver (Capabilities #17, #18) ───────────────────

SeverityGate = Literal["critical", "high", "medium", "low", "none"]
"""Highest severity level allowed in a passing run.

``"none"`` disables the severity gate entirely (the default for
``EmptyPolicy``); ``"critical"`` fails the run on any critical finding;
``"low"`` fails on any non-info finding."""

ViolationKind = Literal[
    "severity_gate",
    "forbidden_rule_id",
    "min_score_overall",
    "required_dimension",
]
"""Why the policy gate rejected the run."""

_VALID_DIMENSIONS: frozenset[str] = frozenset(
    {
        "architecture",
        "security",
        "quality",
        "documentation",
        "maintainability",
        "performance",
    }
)


class Policy(BaseModel, frozen=True):
    """Org governance: severity gates, weight overrides, required dimensions.

    Loaded from ``.spectra-policy.yml`` at the repo root via
    ``YamlPolicyAdapter``. Empty file → ``EmptyPolicy()`` no-op.

    Attributes:
        version: Schema version (currently 1). Bumped on breaking change.
        severity_gate: Highest severity allowed; ``"none"`` disables the gate.
        dimension_overrides: Override default dimension weights. Keys must
            be one of the six known ``Dimension`` literals; values must be
            finite, non-negative and not all zero. The weights are scaled to
            sum to 1. Empty dict means use the defaults.
        min_score_overall: Optional floor for the ScoreCard's overall_score.
            ``None`` disables the check.
        forbidden_rule_ids: Tuple of ``rule_id`` values that fail the run on
            any single occurrence — independent of the severity gate.
        required_dimensions: Tuple of dimensions that must appear in
            ``score_card.dimensions``. A missing dimension fails the gate
            even if no findings exist (catches silent agent failures).
    """

    # A misspelt key must fail the run: ignored, its gate would never apply.
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    severity_gate: SeverityGate = "none"
    dimension_overrides: dict[Dimension, float] = Field(default_factory=dict)
    min_score_overall: float | None = Field(default=None, ge=0.0, le=100.0)
    forbidden_rule_ids: tuple[str, ...] = ()
    required_dimensions: tuple[Dimension, ...] = ()

    @field_validator("dimension_overrides")
    @classmethod
    def _validate_overrides(cls, value: dict[str, float]) -> dict[str, float]:
        """Reject unknown dimensions or negative weights."""
        for dim, weight in value.items():
            if dim not in _VALID_DIMENSIONS:
                msg = f"unknown dimension in override: {dim!r}"
                raise ValueError(msg)
            if weight < 0 or not math.isfinite(weight):
                msg = f"dimension weight must be a non-negative number: {dim}={weight}"
                raise ValueError(msg)
        if len(value) == len(_VALID_DIMENSIONS) and not any(value.values()):
            raise ValueError("at least one dimension weight must be above 0")
        if not math.isfinite(sum(value.values())):
            raise ValueError("dimension weights are too large to add up")
        return value


def EmptyPolicy() -> Policy:  # noqa: N802 — Capital E intentional; reads as constructor
    """No-op policy used when ``.spectra-policy.yml`` is absent."""
    return Policy()


class Violation(BaseModel, frozen=True):
    """One reason the policy gate rejected the run.

    Attributes:
        kind: Which rule fired (severity_gate, forbidden_rule_id, …).
        message: Human-readable, ≤80 chars, brand-voice ✗-style.
        finding_id: Optional Finding.id when the violation cites a specific finding.
        rule_id: Optional rule_id for forbidden-rule violations.
        dimension: Optional dimension for required-dimension violations.
    """

    model_config = ConfigDict(frozen=True)

    kind: ViolationKind
    message: str
    finding_id: str | None = None
    rule_id: str | None = None
    dimension: Dimension | None = None


# ── Waivers (#18) ─────────────────────────────────────────────

_DEFAULT_WAIVER_TTL_DAYS: int = 180
_MIN_WAIVER_REASON_LEN: int = 10


def _default_waiver_expiry() -> datetime:
    """Return ``utcnow + 180d`` for the default waiver TTL."""
    return datetime.now(UTC) + timedelta(days=_DEFAULT_WAIVER_TTL_DAYS)


class Waiver(BaseModel, frozen=True):
    """One signed entry in ``.spectra-waivers.yml``.

    The ``finding_signature`` is a stable hash of
    ``blake2b(file_path || rule_id || severity)`` so waivers survive
    cosmetic finding renumbering. The ``signature`` field is an Ed25519
    signature over the canonical JSON of every other field; verified by
    the loader against the public keys in ``.spectra-approvers.yml``.

    Attributes:
        repo_signature: 32-hex blake2b of the repo's file tree at waiver time.
        finding_signature: blake2b(file_path||rule_id||severity) — 16 hex chars.
        reason: Human-readable justification (>=10 chars).
        waived_by: Approver display name (must match ``.spectra-approvers.yml``).
        waived_at: UTC datetime the waiver was signed.
        expires_at: UTC datetime the waiver becomes void (default +180d).
        signature: Hex-encoded Ed25519 signature (64 bytes → 128 hex chars).
    """

    model_config = ConfigDict(frozen=True)

    repo_signature: str
    finding_signature: str
    reason: str = Field(min_length=_MIN_WAIVER_REASON_LEN)
    waived_by: str
    waived_at: datetime
    expires_at: datetime = Field(default_factory=_default_waiver_expiry)
    signature: str = ""
    """Hex-encoded Ed25519 signature. Empty string allowed for the
    canonical-payload step that PRECEDES signing; loaders reject any
    waiver with an empty signature on disk."""

    def is_expired(self, now: datetime) -> bool:
        """Return True when ``now`` is at or past ``expires_at``."""
        return now >= self.expires_at


class Approver(BaseModel, frozen=True):
    """One entry in ``.spectra-approvers.yml`` — public keys for waiver verification.

    Attributes:
        name: Display name (matches ``Waiver.waived_by``).
        email: Contact email for audit.
        public_key: 32-byte Ed25519 public key, hex-encoded (64 chars).
    """

    model_config = ConfigDict(frozen=True)

    name: str
    email: str
    public_key: str = Field(min_length=64, max_length=64)


class RepoRegistryEntry(BaseModel, frozen=True):
    """One row of ``portfolio_repos`` — a registered repo + tags + last scan (#26).

    The portfolio scheduler (``spectra portfolio scan``) iterates over
    these to dispatch the analyzer. ``last_scan_at`` is updated by the
    registry adapter after each successful scan; ``--since`` skips
    entries whose last scan is fresher than the threshold.

    Two entries are equal when ``repo_url`` matches — the URL is the
    natural primary key inside one Spectra installation. Tags are a
    free-form list (e.g. ``team:payments``, ``tier:1``); the registry
    adapter never interprets them, only round-trips them as JSON.

    Attributes:
        repo_url: HTTPS URL or local path. Stored verbatim.
        added_at: UTC timestamp the entry was first registered.
        last_scan_at: UTC timestamp of the most recent successful scan,
            or ``None`` for never-scanned entries.
        tags: Frozen tuple of free-form labels. Order is preserved by
            the adapter so users see the same order they passed.
    """

    model_config = ConfigDict(frozen=True)

    repo_url: str = Field(min_length=1)
    added_at: datetime
    last_scan_at: datetime | None = None
    tags: tuple[str, ...] = ()

    def has_tag(self, tag: str) -> bool:
        """Return True when ``tag`` is a case-sensitive member of ``tags``."""
        return tag in self.tags

    def is_stale(self, now: datetime, max_age: timedelta) -> bool:
        """Return True when the entry is due for a rescan.

        Never-scanned entries are always stale. The threshold is half-open
        — a scan exactly ``max_age`` old is still fresh — so customers
        who run ``portfolio scan --since 7d`` on a weekly cron get
        deterministic behaviour.
        """
        if self.last_scan_at is None:
            return True
        return (now - self.last_scan_at) > max_age


def compute_finding_signature(
    file_path: str,
    rule_id: str,
    severity: str,
) -> str:
    """Stable blake2b hash used to identify a waivable finding.

    Defined in entities so both the use-case layer (filtering during
    pipeline) and the CLI seam (signing waivers) share one definition.

    Args:
        file_path: Repo-relative path of the finding's location.
        rule_id: Rule identifier; empty string for findings without one.
        severity: Severity literal value.

    Returns:
        16-character hex digest.
    """
    import hashlib

    h = hashlib.blake2b(digest_size=8)
    h.update(file_path.encode("utf-8"))
    h.update(b"\x00")
    h.update(rule_id.encode("utf-8"))
    h.update(b"\x00")
    h.update(severity.encode("utf-8"))
    return h.hexdigest()
