"""Facade — orchestrates the 6-stage analysis pipeline.

Stages:
    1. INGEST — Clone repo and extract file tree (handled externally).
    2. PLAN — MetaPrompter creates per-agent focus areas.
    3. ANALYZE — 6 specialists run in parallel via ``asyncio.gather``.
    4. MERGE — Deduplicate findings and validate file paths.
    5. CRITIQUE — CritiqueAgent validates findings (adaptive thinking).
    6. REPORT — Build ``AnalysisReport`` with computed ScoreCard.

ADR references in this module: ADR-002 (parallel agent pipeline),
ADR-008 (adaptive thinking), ADR-009 (batch granularity), ADR-011
(prompt-injection isolation). See ``docs/architecture/adr/`` and
``docs/glossary.md`` for the at-a-glance ADR index.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from hashlib import blake2b
from typing import TYPE_CHECKING, Literal, cast, get_args

from spectra.entities.audit import AuditEvent, AuditTarget, Identity, new_event_id
from spectra.entities.enums import AgentRole, Dimension, coerce_severity
from spectra.entities.errors import ERRORS, AgentError, BudgetExceededError, SpectraError, strip_code_fence
from spectra.entities.models import (
    DEFAULT_DIMENSION_SCORE,
    INJECTION_RULE_ID,
    AgentOutput,
    AgentRunConfig,
    AnalysisReport,
    AnalysisRequest,
    BatchCacheKey,
    BatchPrompt,
    Codebase,
    DimensionScore,
    FileLocation,
    Finding,
    NotifierMessage,
    RepoCacheKey,
    ReportSummary,
    ScoreCard,
    TokenBudget,
    ValidationStatus,
    Waiver,
    estimate_cache_savings,
    estimate_cost,
    score_to_grade,
)
from spectra.use_cases.ai_lint_text import sanitize_untrusted
from spectra.use_cases.alerts import alert_text, finding_message, keep_unchecked_keys, new_critical_findings
from spectra.use_cases.audit import safe_emit, safe_flush
from spectra.use_cases.cache_identity import (
    ReportInputs,
    agent_config_version,
    agent_configs_version,
    batch_signature,
    prompt_signature,
    report_signature,
    split_findings_by_batch,
)
from spectra.use_cases.cost_gate import CostGate, CostLimits, MeteredAgent
from spectra.use_cases.drift_detection import detect_drift, render_drift_message
from spectra.use_cases.injection_scanner import scan_files_for_injection
from spectra.use_cases.interfaces import (
    AuditPort,
    CachePort,
    CacheWarmer,
    CostTrackerPort,
    GitPort,
    MemoryPort,
    NotifierPort,
    ProgressObserver,
    RateCoordinatorPort,
    ReportStorePort,
    Span,
    TokenPort,
    TracerPort,
)
from spectra.use_cases.manage_token_budget import (
    DIMENSION_WEIGHTS,
    allocate_specialist_budgets,
    check_budget_remaining,
)
from spectra.use_cases.memory_context import build_prior_context_paragraph
from spectra.use_cases.memory_payloads import MAX_ADR_EVENTS, build_scan_completed_event
from spectra.use_cases.notifications import safe_send
from spectra.use_cases.orchestrate_agents import (
    AnalysisAgent,
    evaluate_results,
    gate_rate,
    merge_batches,
    run_specialists,
    run_specialists_batched,
    run_specialists_with_budget,
)
from spectra.use_cases.policy_evaluation import SEVERITY_RANK
from spectra.use_cases.repo_identity import repo_identity
from spectra.use_cases.source_file_selection import (
    MAX_PLANNED_FILES,
    add_planned_files,
    is_ops_file,
    is_root_readme,
)
from spectra.use_cases.tracing import public_repo_label, safe_span
from spectra.use_cases.waiver_filter import (
    InlinePragma,
    drop_ignored_findings,
    filter_findings_by_waivers,
    parse_inline_pragmas,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    CacheKeyFactory = Callable[[str], RepoCacheKey]

_log = logging.getLogger("spectra.pipeline")


# ── Pipeline context ─────────────────────────────────────────


@dataclass(frozen=True)
class CacheVersions:
    """Four-tuple of versions that compose every Phase 3 cache key.

    Held on ``PipelineContext`` rather than read off the adapter so the
    use case never introspects infrastructure state — preserving the
    dependency rule. Built once by the composition root.
    """

    model_versions: str
    prompt_versions: str
    schema_version: str
    spectra_version: str


@dataclass(frozen=True)
class PipelineContext:
    """Immutable config: request, codebase, agents, ports, and pre-read sources.

    Bundles every input the 6-stage pipeline needs into a single value object
    so the public ``analyze_repository`` entry point honours the ≤3-parameter
    rule (Fowler: Replace Long Parameter List with Parameter Object).

    Phase 2 cache hooks are optional: ``cache_port=None`` (the default and
    the wiring used when ``--no-cache`` is passed at the CLI) skips both
    the read and the write. ``force_cache_bypass=True`` ignores any hit
    on read but still refreshes the cache on a successful run.
    """

    request: AnalysisRequest
    codebase: Codebase
    meta_prompter: AnalysisAgent
    specialists: list[AnalysisAgent]
    critique_agent: AnalysisAgent | None = None
    git_port: GitPort | None = None
    token_port: TokenPort | None = None
    """Counts the tokens of files the plan adds. ``None`` uses a high estimate."""
    observer: ProgressObserver | None = None
    source_files: dict[str, str] | None = None
    cache_port: CachePort | None = None
    cache_warmer: CacheWarmer | None = None
    """Set with a remote cache tier; copies remote entries to ``cache_port``."""
    cache_key_factory: CacheKeyFactory | None = None
    force_cache_bypass: bool = False
    cache_versions: CacheVersions | None = None
    audit_port: AuditPort | None = None
    actor: Identity | None = None
    spectra_version: str = "0.0.0"
    run_id: str = ""
    waivers: tuple[Waiver, ...] = ()
    """Capability #18: signature-verified, non-expired waivers loaded from
    ``.spectra-waivers.yml``. Findings whose composite signature matches
    any entry are dropped before the report is built. Default empty
    tuple = no waivers (current behaviour preserved)."""
    expired_waivers: tuple[Waiver, ...] = ()
    """Verified waivers past ``expires_at`` — surfaced on the report so
    the team knows the gate has gaps that need rotation."""
    protected_rules: tuple[str, ...] = ()
    """``forbidden_rule_ids`` of the active policy: an ignore comment cannot
    hide them, because a pull request can add one."""
    weight_overrides: Mapping[Dimension, float] = field(default_factory=dict)
    """``dimension_overrides`` of the active policy: they replace the default
    weight of the dimensions they name."""
    cost_tracker: CostTrackerPort | None = None
    """SPEC-014: ledger behind the two caps below. ``None`` (the default)
    disables both."""
    max_cost_usd: float | None = None
    """Per-run USD cap. ``None`` disables it."""
    max_cost_per_hour: float | None = None
    """USD cap over every run the tracker recorded in the last hour.
    ``None`` disables it."""
    report_store: ReportStorePort | None = None
    """#25 + ADR-022: when wired, the pipeline writes a ``ReportSummary``
    after the report is built. Failure is non-fatal — same pattern as
    the audit port. ``None`` (the default) skips history persistence."""
    tracer: TracerPort | None = None
    """ADR-023: span-emitting tracer. ``None`` (default) means tracing
    is disabled — every ``safe_span(ctx.tracer, ...)`` call falls back
    to the no-op span. Wired by the composition root only when
    ``--otel-endpoint`` is supplied."""
    team: str = "default"
    """ADR-023 §4: cost-attribution team tag. Stamped on the root span
    + every per-agent span so the CFO query (``sum by (spectra.team)
    (cost.usd)``) can break Anthropic spend down by team."""
    rate_coordinator: RateCoordinatorPort | None = None
    """#22 + ADR-013: when wired, every specialist Anthropic call awaits
    one token from the coordinator before issuing the request. ``None``
    (the default) preserves prior behaviour — only the in-process
    semaphore caps concurrency. The composition root selects between
    InMemoryRateAdapter (solo runs with --rate-limit-rpm) and
    RedisRateAdapter (fleet mode against a shared Redis)."""
    notifier: NotifierPort | None = None
    """#27 + #34: outbound webhook for drift events and per-finding
    critical alerts. ``None`` (default) skips notification — the scan
    still runs to completion. Wired by the composition root only when
    ``--notify-webhook`` is supplied."""
    drift_alert_enabled: bool = True
    """#27: when True (the default) the post-scan hook runs drift
    detection and fires the notifier on any DriftEvent. Operators flip
    via ``--no-drift-alert`` for noisy or experimental repos."""
    report_url: str | None = None
    """#27 + #34: optional deeplink to the rendered HTML report. Embedded
    into notifier messages as the "Open report" action when set."""
    memory_port: MemoryPort | None = None
    """#50 + ADR-025: per-repo memory log. When wired, Stage 2 reads prior
    ``scan_completed`` + ``waiver_added`` + ``adr_ingested`` events to
    inject ``Prior context: ...`` into the MetaPrompter plan; Stage 6
    deposits one ``scan_completed`` event after the cache write. ``None``
    (default) preserves prior behaviour — no reads, no writes. Wired by
    the composition root when ``--no-memory`` is not set."""
    agent_configs: Mapping[AgentRole, AgentRunConfig] | None = None
    """Resolved model + effort per role. Part of every cache key, so a run
    with different settings never reuses results from the old ones."""
    agent_timeout_seconds: float = 120.0
    """Per-specialist ``asyncio.wait_for`` limit. 120s for Anthropic. The
    composition root raises it for providers whose reasoning models take
    longer at the same effort (see ``docs/providers.md``)."""


@dataclass
class _PipelineState:
    """Mutable accumulator for in-flight pipeline data."""

    budget: TokenBudget = field(default_factory=TokenBudget)
    agent_outputs: list[AgentOutput] = field(default_factory=list)
    tokens_used: int = 0
    start_time: float = 0.0
    source_files: dict[str, str] | None = None
    planned_only: frozenset[str] = frozenset()
    """Files that were read only because the plan asked for them."""
    analysis: _AnalysisResult | None = None
    flagged_files: tuple[str, ...] = ()
    """ADR-011 §3: paths whose content matched a prompt-injection marker
    in the regex pre-flight. Empty when the repo is clean. Surfaced to
    the CritiqueAgent as structured evidence — never used to gate the
    pipeline."""
    report_key: RepoCacheKey | None = None
    """Full-report cache key, computed once before any agent runs. A local
    file edited mid-run must not relabel this report as the new content."""
    critique_outcome: Literal["not-run", "ok", "failed"] = "not-run"
    """Whether the CritiqueAgent ran and returned a verdict we could read."""
    cost_gate: CostGate | None = None
    """SPEC-014: enforces the cost caps; ``None`` when the run has none."""
    analyzed_roles: frozenset[AgentRole] = frozenset()
    """Specialists that finished with something to analyze, cached or fresh.
    One the planner gave no files succeeds without having looked at anything."""


@dataclass(frozen=True)
class _AnalysisResult:
    """Immutable result from the analysis stage."""

    results: list[AgentOutput | Exception]
    failed_roles: list[AgentRole]
    is_degraded: bool
    successes: list[AgentOutput]


def _require_analysis(state: _PipelineState) -> _AnalysisResult:
    """Return the analysis result, asserting the analyze stage already ran.

    ``state.analysis`` is ``None`` only before Stage 3 completes. Every
    caller below runs strictly after merge, so a ``None`` here is a
    programming invariant violation, not a recoverable condition.
    """
    if state.analysis is None:
        msg = "analysis stage has not populated state.analysis"
        raise RuntimeError(msg)
    return state.analysis


@dataclass(frozen=True)
class _StageOutput:
    """Output from critique pipeline: findings + insights + state.

    ``is_compromised`` (ADR-011 §2) is True when the CritiqueAgent
    appended at least one ``SPEC-PROMPT-INJECTION-DETECTED`` finding to
    the response. The orchestrator surfaces this on the final
    ``AnalysisReport`` so renderers and CI gates can act on it.
    """

    findings: tuple[Finding, ...]
    insights: tuple[str, ...]
    is_compromised: bool = False


@dataclass(frozen=True)
class _ReportMeta:
    """Computed metadata for the final report."""

    duration: float
    tokens: int
    cost: float
    cost_saved: float
    agents: tuple[AgentRole, ...]
    is_degraded: bool
    degraded_dims: tuple[Dimension, ...]
    hallucinations: int


# ── Public entry point ────────────────────────────────────────


async def analyze_repository(ctx: PipelineContext) -> AnalysisReport:
    """Run the full 6-stage analysis pipeline.

    This is the main entry point for the use-case layer. It
    coordinates planning, parallel analysis, merging, critique,
    and report assembly.

    Args:
        ctx: Immutable pipeline context bundling the request,
            codebase, agents, ports, and any pre-read source files.

    Returns:
        Complete analysis report with scores and findings.
    """
    state = _PipelineState(
        start_time=time.monotonic(),
        source_files=ctx.source_files,
        cost_gate=_build_cost_gate(ctx),
    )
    return await _run_pipeline(ctx, state)


def _build_cost_gate(ctx: PipelineContext) -> CostGate | None:
    """Return the gate for this run, or ``None`` when no cap applies."""
    limits = CostLimits(per_run=ctx.max_cost_usd, per_hour=ctx.max_cost_per_hour)
    if ctx.cost_tracker is None or not limits.is_set:
        return None
    return CostGate(ctx.cost_tracker, limits)


def _abort_if_cap_left_nothing(state: _PipelineState) -> None:
    """Raise SPEC-014 when a cost cap stopped the run before any analysis.

    With nothing analyzed there is nothing to grade, and an empty report
    would look like a clean one.
    """
    if state.cost_gate is None or state.cost_gate.stop is None:
        return
    if not state.analyzed_roles:
        raise state.cost_gate.error()


async def _run_pipeline(
    ctx: PipelineContext,
    state: _PipelineState,
) -> AnalysisReport:
    """Thin coordinator that delegates to stage functions.

    Wraps the entire pipeline in a root span (``spectra.analyze_repository``)
    so every per-stage and per-agent span hangs off one trace tree.
    """
    await _emit_audit(ctx, "scan.started", {"repo": ctx.codebase.repo_name})
    with safe_span(ctx.tracer, "spectra.analyze_repository", _root_span_attrs(ctx)) as root:
        try:
            return await _run_pipeline_body(ctx, state, root)
        finally:
            await safe_flush(ctx.audit_port)


async def _run_pipeline_body(
    ctx: PipelineContext,
    state: _PipelineState,
    root: Span,
) -> AnalysisReport:
    """Inner coordinator — kept separate so the root span scope is unambiguous."""
    try:
        state.report_key = await _resolve_cache_key(ctx)
        await _warm_report(ctx, state.report_key)
        cached = _try_serve_from_cache(ctx, state.report_key)
        if cached is not None:
            root.set_attribute("cache.short_circuit", value=True)
            with safe_span(ctx.tracer, "spectra.stage.cache_short_circuit"):
                await _emit_audit(ctx, "cache.hit", {"served_from_cache": True})
                # The scan cost nothing, so history must not count its price twice.
                await _record_and_alert(ctx, cached.model_copy(update={"total_cost_usd": 0.0}))
                await _emit_scan_completed(ctx, cached)
                await _safe_deposit_scan_completed(ctx, cached)
            _stamp_report_attrs(root, cached)
            return cached
        plan = await _run_plan_stage(ctx, state)
        await _resolve_source_files(ctx, plan, state)
        state.analysis = await _run_analyze_stage(ctx, plan, state)
        _abort_if_cap_left_nothing(state)
        _abort_if_all_failed(state.analysis)
        _abort_if_nothing_counts(state.analysis, ctx.weight_overrides)
        with safe_span(ctx.tracer, "spectra.stage.merge"):
            findings = _run_merge_stage(state, ctx)
        output = await _run_critique_pipeline(ctx, findings, state)
        suppressed = _apply_waivers_and_pragmas(ctx, output.findings, state)
        output_with_waivers = _StageOutput(
            findings=suppressed.findings,
            insights=output.insights,
            is_compromised=output.is_compromised,
        )
        with safe_span(ctx.tracer, "spectra.stage.report"):
            report = _build_report(
                ctx,
                state,
                output_with_waivers,
                waived_count=suppressed.waived_count,
                expired_count=len(ctx.expired_waivers),
            )
            _store_in_cache(ctx, state, report)
            await _record_and_alert(ctx, report)
            await _emit_scan_completed(ctx, report)
            await _safe_deposit_scan_completed(ctx, report)
        _stamp_report_attrs(root, report)
        return report
    except Exception as exc:
        root.record_exception(exc)
        await _emit_audit(ctx, "scan.failed", {"error": _failure_label(exc)})
        raise


def _root_span_attrs(ctx: PipelineContext) -> dict[str, str | int | float | bool]:
    """Build the root-span attribute set (ADR-023 §4 cost-attribution tags)."""
    attrs: dict[str, str | int | float | bool] = {
        "spectra.team": ctx.team,
        "spectra.repo_url": public_repo_label(ctx.request.repo_url, ctx.codebase.repo_name),
        "spectra.repo_name": ctx.codebase.repo_name,
        "spectra.version": ctx.spectra_version,
    }
    sig = _try_cache_signature(ctx)
    if sig is not None:
        attrs["spectra.repo_signature"] = sig
    if ctx.run_id:
        attrs["spectra.run_id"] = ctx.run_id
    return attrs


def _stamp_report_attrs(root: Span, report: AnalysisReport) -> None:
    """Copy the final report's headline metrics onto the root span."""
    root.set_attribute("spectra.score", float(report.score_card.overall_score))
    root.set_attribute("spectra.findings", len(report.findings))
    root.set_attribute("spectra.tokens", int(report.total_tokens_used))
    root.set_attribute("cost.usd", float(report.total_cost_usd))
    root.set_attribute("spectra.is_degraded", value=bool(report.is_degraded))


async def _emit_audit(
    ctx: PipelineContext,
    event: str,
    payload: dict[str, str | int | float | bool] | None = None,
) -> None:
    """Best-effort emit of an audit event tied to the run context.

    Skips silently when the run has no actor or audit port wired.
    """
    if ctx.audit_port is None or ctx.actor is None:
        return
    try:
        evt = AuditEvent(
            event_id=new_event_id(),
            ts=datetime.now(UTC),
            event=event,  # type: ignore[arg-type]
            actor=ctx.actor,
            target=AuditTarget(
                repo_signature=_repo_signature_for_audit(ctx),
                run_id=ctx.run_id or None,
            ),
            payload=payload or {},
            spectra_version=ctx.spectra_version,
            run_id=ctx.run_id or None,
        )
    except (ValueError, TypeError):
        # Payload validation failure is best-effort; never abort.
        return
    await safe_emit(ctx.audit_port, evt)


async def _emit_scan_completed(ctx: PipelineContext, report: AnalysisReport) -> None:
    """Emit ``scan.completed`` (or scan.degraded / scan.compromised) for ``report``."""
    payload: dict[str, str | int | float | bool] = {
        "score": float(round(report.score_card.overall_score, 2)),
        "findings": len(report.findings),
        "tokens": int(report.total_tokens_used),
        "cost_usd": float(round(report.total_cost_usd, 4)),
    }
    if report.is_compromised:
        await _emit_audit(ctx, "scan.compromised", payload)
    elif report.cost_stop is not None:
        await _emit_audit(ctx, "scan.budget_exceeded", payload)
    elif report.is_degraded:
        await _emit_audit(ctx, "scan.degraded", payload)
    else:
        await _emit_audit(ctx, "scan.completed", payload)


def _repo_signature_for_audit(ctx: PipelineContext) -> str:
    """Stable repo signature for the audit target (file-tree blake2b)."""
    cached = _try_cache_signature(ctx)
    if cached is not None:
        return cached
    digest = blake2b(digest_size=16)
    for path in ctx.codebase.file_tree:
        digest.update(path.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def _try_cache_signature(ctx: PipelineContext) -> str | None:
    """Best-effort delegation to the cache port's signature computation."""
    if ctx.cache_port is None:
        return None
    try:
        return ctx.cache_port.compute_repo_signature(ctx.codebase.file_tree)
    except Exception as exc:
        _log.debug("compute_repo_signature failed for audit target: %s", exc)
        return None


def _failure_label(exc: Exception) -> str:
    """Name an exception without its text, which can quote code or a login."""
    error = getattr(exc, "error", None)
    return f"{error.code} {type(exc).__name__}" if isinstance(error, SpectraError) else type(exc).__name__


@dataclass(frozen=True)
class _SuppressionResult:
    """Findings post-waiver + tally of how many were dropped."""

    findings: tuple[Finding, ...]
    waived_count: int


def _apply_waivers_and_pragmas(
    ctx: PipelineContext,
    findings: tuple[Finding, ...],
    state: _PipelineState,
) -> _SuppressionResult:
    """Drop findings matched by ``.spectra-waivers.yml`` or inline pragmas.

    Inline pragmas are scanned across the source files we read for the
    specialists (``state.source_files``). Each one drops only the finding
    with that rule on the next line.

    Args:
        ctx: Pipeline context carrying the verified waiver tuple.
        findings: Findings emerging from the critique stage.
        state: Mutable state holding the pre-read source files.

    Returns:
        Filtered findings + the count of suppressions for the report.
    """
    pragmas = _scan_pragmas(state.source_files)
    kept = drop_ignored_findings(findings, pragmas, ctx.protected_rules)
    filtered = filter_findings_by_waivers(kept, ctx.waivers)
    return _SuppressionResult(filtered, waived_count=len(findings) - len(filtered))


def _scan_pragmas(source_files: dict[str, str] | None) -> tuple[InlinePragma, ...]:
    """Aggregate inline pragmas across every file we read for analysis."""
    if not source_files:
        return ()
    out: list[InlinePragma] = []
    for path, content in source_files.items():
        out.extend(parse_inline_pragmas(path, content))
    return tuple(out)


# ── #25 + ADR-022: history-store persistence ─────────────────


async def _record_and_alert(ctx: PipelineContext, report: AnalysisReport) -> None:
    """Save the scan to history, and alert about what the previous one did not have."""
    previous = await _try_fetch_latest_history(ctx)
    await _safe_persist_history(ctx, report, previous)
    await _safe_post_scan_alerts(ctx, report, previous_summary=previous)


async def _safe_persist_history(
    ctx: PipelineContext,
    report: AnalysisReport,
    previous: ReportSummary | None,
) -> None:
    """Best-effort write of a ``ReportSummary`` to the history store.

    Failure is non-fatal — same contract as the audit port. A history
    outage MUST never abort the pipeline; the operator already has the
    full report in hand. We log + continue.
    """
    if ctx.report_store is None:
        return
    try:
        repo_signature = repo_identity(ctx.request.repo_url)
        summary = ReportSummary.from_report(
            report=report,
            scan_id=ctx.run_id or new_event_id(),
            repo_signature=repo_signature,
            timestamp=datetime.now(UTC),
            model_versions=_history_model_versions(ctx),
            prompt_versions=_history_prompt_versions(ctx),
            spectra_version=ctx.spectra_version,
        )
        await ctx.report_store.store(keep_unchecked_keys(summary, report.degraded_dimensions, previous))
    except Exception as exc:
        _log.warning("Report store write failed (non-fatal): %s: %s", type(exc).__name__, exc)


def _history_model_versions(ctx: PipelineContext) -> str:
    """Pull model versions from the cache run-context if bound, else default."""
    if ctx.cache_versions is not None:
        return ctx.cache_versions.model_versions
    return "unknown"


def _history_prompt_versions(ctx: PipelineContext) -> str:
    """Pull prompt versions from the cache run-context if bound, else default."""
    if ctx.cache_versions is not None:
        return ctx.cache_versions.prompt_versions
    return "unknown"


# ── #27: post-scan drift alert ──────────────────────────────


async def _safe_drift_alert(
    *,
    notifier: NotifierPort | None,
    history: ReportStorePort | None,
    repo_signature: str,
    repo_name: str,
    report_url: str | None,
) -> None:
    """Run drift detection against history; fire one notifier message on drop.

    Best-effort and non-fatal — exact same contract as the audit and
    history hooks. A None notifier or history store is a valid
    configuration (drift alerts disabled for this run). Any exception
    from drift detection or the notifier is logged + swallowed so the
    pipeline cannot abort on alerting failures.
    """
    if notifier is None or history is None:
        return
    try:
        events = await detect_drift(history, repo_signature=repo_signature)
    except Exception as exc:
        _log.warning("Drift detection failed (non-fatal): %s: %s", type(exc).__name__, exc)
        return
    if not events:
        return
    body = render_drift_message(repo_name=repo_name, events=events)
    overall = next((e for e in events if e.dimension == "overall"), events[0])
    repo_name = alert_text(repo_name)
    title = (
        f"Spectra: {repo_name} dropped from {overall.previous_grade} to {overall.current_grade}"
        if overall.dimension == "overall"
        else f"Spectra: {repo_name} drift on {overall.dimension}"
    )
    severity = "critical" if overall.delta <= -15 else "high" if overall.delta <= -10 else "medium"
    msg = NotifierMessage(
        title=title,
        body_markdown=body,
        severity=severity,  # type: ignore[arg-type]
        link_url=report_url,
    )
    await safe_send(notifier, msg)


# ── #34: per-finding critical alert ─────────────────────────


async def _safe_critical_finding_alert(
    *,
    notifier: NotifierPort | None,
    new_critical_findings: tuple[Finding, ...],
    repo_name: str,
    report_url: str | None,
) -> None:
    """Fire one notifier message per NEW critical/high finding (#34).

    Idempotency lives at the call site: the orchestrator passes only
    the findings that the previous scan did not have. Best-effort and non-fatal.
    """
    if notifier is None or not new_critical_findings:
        return
    for finding in new_critical_findings:
        await safe_send(notifier, finding_message(finding, repo_name, report_url))


async def _try_fetch_latest_history(ctx: PipelineContext) -> ReportSummary | None:
    """Fetch the previous summary for this repo; return None on any failure."""
    if ctx.report_store is None:
        return None
    try:
        return await ctx.report_store.latest(repo_identity(ctx.request.repo_url))
    except Exception as exc:
        _log.debug("Latest-history lookup failed (non-fatal): %s: %s", type(exc).__name__, exc)
        return None


async def _safe_post_scan_alerts(
    ctx: PipelineContext,
    report: AnalysisReport,
    *,
    previous_summary: ReportSummary | None,
) -> None:
    """Run the drift hook + per-finding critical alert hook (#27 + #34)."""
    if ctx.notifier is None:
        return
    if ctx.drift_alert_enabled:
        await _safe_drift_alert(
            notifier=ctx.notifier,
            history=ctx.report_store,
            repo_signature=repo_identity(ctx.request.repo_url),
            repo_name=ctx.codebase.repo_name,
            report_url=ctx.report_url,
        )
    new_criticals = new_critical_findings(report.findings, previous_summary)
    if new_criticals:
        await _safe_critical_finding_alert(
            notifier=ctx.notifier,
            new_critical_findings=new_criticals,
            repo_name=ctx.codebase.repo_name,
            report_url=ctx.report_url,
        )


# ── Phase 2: repo-level cache short-circuit ───────────────────


def _cache_or[T](default: T, action: Callable[[], T]) -> T:
    """Run a cache operation; on SPEC-010 warn and return ``default``.

    Cache failures are never fatal: the analysis is worth more than the row.
    """
    try:
        return action()
    except AgentError as exc:
        _log.warning("Cache operation skipped: %s", exc)
        return default


async def _warm_report(ctx: PipelineContext, key: RepoCacheKey | None) -> None:
    """Bring a remote copy of the report into the local tier, if there is one."""
    if key is not None and ctx.cache_warmer is not None and not ctx.force_cache_bypass:
        await ctx.cache_warmer.warm_report(key)


async def _warm_batches(ctx: PipelineContext, batches: dict[AgentRole, list[BatchPrompt]]) -> None:
    """Bring remote copies of every planned batch into the local tier."""
    warmer = ctx.cache_warmer
    if warmer is None:
        return
    keys = [_build_batch_cache_key(ctx, role, b.batch_id) for role, items in batches.items() for b in items]
    await asyncio.gather(*(warmer.warm_batch(key) for key in keys if key is not None))


def _try_serve_from_cache(ctx: PipelineContext, key: RepoCacheKey | None) -> AnalysisReport | None:
    """Return a cached report when eligible, else ``None``.

    Returns ``None`` when caching is disabled (``cache_port`` or factory
    missing), when ``--force`` bypass is set, or when the cache misses.
    Notifies the observer with a CACHE stage marker on a hit so callers
    surface the "served from cache" message to the user.
    """
    if ctx.cache_port is None or key is None or ctx.force_cache_bypass:
        return None
    port = ctx.cache_port
    cached = _cache_or(None, lambda: port.get_full_report(key))
    if cached is None:
        return None
    _notify(
        ctx.observer,
        "on_stage_start",
        "CACHE",
        "full report served from cache (use --force to re-analyze)",
    )
    return cached


def _store_in_cache(ctx: PipelineContext, state: _PipelineState, report: AnalysisReport) -> None:
    """Write ``report`` to the cache when eligible.

    Skips writes when any agent failed or did not fit a cost cap: a cached
    partial report would be served on every rerun, so the missing dimension
    would never be retried.
    The same goes for a report whose critique failed.
    ``--force`` still triggers a write so the next run benefits from the
    freshly-computed result.
    """
    port, key = ctx.cache_port, state.report_key
    incomplete = report.degraded_dimensions or report.cost_stop is not None or state.critique_outcome == "failed"
    if incomplete or port is None or key is None:
        return
    _cache_or(None, lambda: port.put_full_report(key, report))


async def _resolve_cache_key(ctx: PipelineContext) -> RepoCacheKey | None:
    """Build the ``RepoCacheKey`` for this run, or ``None`` if disabled.

    ``repo_signature`` here is ``<repo>:<inputs>``: the identity that history
    uses, so ``cache clear <url>`` finds the row and two repos with the same
    files never share a report, then a digest of file contents and run settings.
    """
    if ctx.cache_port is None or ctx.cache_key_factory is None:
        return None
    repo = repo_identity(ctx.request.repo_url)
    key = ctx.cache_key_factory(f"{repo}:{report_signature(await _collect_report_inputs(ctx))}")
    if ctx.agent_configs is None:
        return key
    versions = f"{key.model_versions}|{agent_configs_version(ctx.agent_configs)}"
    return key.model_copy(update={"model_versions": versions})


async def _collect_report_inputs(ctx: PipelineContext) -> ReportInputs:
    """Gather the per-run inputs that decide whether a report can be reused."""
    tree = ctx.codebase.file_tree
    hashes = {} if ctx.git_port is None else await compute_file_hashes(ctx.git_port, ctx.codebase, list(tree))
    hashes |= _hash_sources(ctx.source_files)
    return ReportInputs(
        file_tree=tree,
        file_hashes=hashes,
        quick=ctx.request.quick,
        waived=tuple(w.finding_signature for w in ctx.waivers),
        expired=tuple(w.finding_signature for w in ctx.expired_waivers),
        protected_rules=ctx.protected_rules,
        weights=ctx.weight_overrides,
    )


# ── Stage 2: PLAN ────────────────────────────────────────────


async def _safe_deposit_scan_completed(
    ctx: PipelineContext,
    report: AnalysisReport,
) -> None:
    """Append a ``scan_completed`` event to the memory port (post-Stage-6).

    Per ADR-025, write failures degrade to a one-shot WARN — the scan still
    completes and the report still ships. Idempotent on ``ctx.run_id`` via
    ``event.id = f"scan:{run_id}"``; a retried Stage-6 hook is a no-op.
    """
    if ctx.memory_port is None:
        return
    actor = ctx.actor.actor if ctx.actor is not None else "spectra-cli"
    try:
        event = build_scan_completed_event(
            report=report,
            scan_id=ctx.run_id or "unknown",
            repo_url=report.repo_url,
            actor=actor,
        )
        await ctx.memory_port.append_event(event)
    except Exception as exc:
        _log.warning("SPEC-010: memory deposit failed; scan saved without memory entry: %s", exc)


async def _safe_build_memory_context(ctx: PipelineContext) -> str:
    """Query the memory port and render the prior-context paragraph.

    Per ADR-025, ``query_events`` raises ``AgentError(SPEC-010)`` on
    I/O failure. Stage 2 catches and degrades to an empty paragraph —
    the scan continues without prior context rather than aborting.

    Returns an empty string when ``memory_port is None``, when all
    three event streams are empty, or when a read fails.
    """
    if ctx.memory_port is None:
        return ""
    try:
        scans = await ctx.memory_port.query_events(kind="scan_completed", limit=10)
        waivers = await ctx.memory_port.query_events(kind="waiver_added", limit=20)
        adrs = await ctx.memory_port.query_events(kind="adr_ingested", limit=MAX_ADR_EVENTS)
    except Exception as exc:
        _log.warning("SPEC-010: memory unavailable; planning without prior context: %s", exc)
        return ""
    return build_prior_context_paragraph(scans=scans, waivers=waivers, adrs=adrs)


async def _run_plan_stage(
    ctx: PipelineContext,
    state: _PipelineState,
) -> AgentOutput:
    """Execute MetaPrompter (with optional prior-context) and wire token allocations."""
    _notify(ctx.observer, "on_stage_start", "PLAN", "Running MetaPrompter")
    prior_context = await _safe_build_memory_context(ctx)
    planner_input = "\n".join(ctx.codebase.file_tree)
    if state.cost_gate and not state.cost_gate.admit("meta_prompter", [planner_input + prior_context]):
        raise state.cost_gate.error()
    booking = (
        state.cost_gate.book_failure("meta_prompter", planner_input + prior_context)
        if state.cost_gate
        else nullcontext()
    )
    await gate_rate(ctx.rate_coordinator)
    with booking, safe_span(ctx.tracer, "spectra.stage.plan", _stage_attrs(ctx, "plan")) as span:
        if prior_context:
            plan_output = await ctx.meta_prompter.run(  # type: ignore[call-arg]
                planner_input,
                prior_context=prior_context,
            )
        else:
            plan_output = await ctx.meta_prompter.run(planner_input)
        _stamp_agent_attrs(span, plan_output, ctx.team)
    if state.cost_gate:
        state.cost_gate.record(planner_input + prior_context, plan_output)
    _track_output(state, plan_output)
    _notify(ctx.observer, "on_stage_complete", "PLAN", "Plan ready")
    allocs = _extract_token_allocations(plan_output.raw_response)
    allocate_specialist_budgets(state.budget, allocs)
    return plan_output


def _stage_attrs(ctx: PipelineContext, stage: str) -> dict[str, str | int | float | bool]:
    """Attribute baseline for a per-stage span (team + stage label)."""
    return {"spectra.team": ctx.team, "spectra.stage": stage}


def _stamp_agent_attrs(span: Span, output: AgentOutput, team: str) -> None:
    """Stamp cost + token + role attributes on a span from an AgentOutput.

    Called for both the MetaPrompter (stage.plan) and per-specialist
    spans (agent.*). Cost is computed from the same ``estimate_cost``
    used by the report so the span value never disagrees with the
    user-facing total.
    """
    span.set_attribute("agent.role", output.agent_role)
    span.set_attribute("tokens.total", int(output.tokens_used))
    span.set_attribute("agent.duration_seconds", float(output.duration_seconds))
    span.set_attribute("cost.usd", float(estimate_cost((output,))))
    span.set_attribute("spectra.team", team)


async def _resolve_source_files(
    ctx: PipelineContext,
    plan_output: AgentOutput,
    state: _PipelineState,
) -> None:
    """Read the files the plan names, and put them ahead of the preloaded ones."""
    if ctx.git_port is None:
        return
    preloaded = state.source_files or {}
    wanted = _extract_plan_files(plan_output.raw_response) & set(ctx.codebase.file_tree)
    paths = sorted(wanted - set(preloaded))
    if preloaded:
        paths = paths[:MAX_PLANNED_FILES]
        state.planned_only = frozenset(paths)
    planned = await _read_planned_files(ctx.git_port, ctx.codebase, paths)
    if preloaded:
        planned |= {path: preloaded[path] for path in sorted(wanted & set(preloaded))}
        planned = add_planned_files(preloaded, planned, ctx.token_port.count if ctx.token_port else None)
    state.source_files = planned


# ── Stage 3: ANALYZE ─────────────────────────────────────────


async def _run_analyze_stage(
    ctx: PipelineContext,
    plan_output: AgentOutput,
    state: _PipelineState,
) -> _AnalysisResult:
    """Run 6 specialists in parallel and collect results."""
    _notify(ctx.observer, "on_stage_start", "ANALYZE", "Running specialists")
    with safe_span(ctx.tracer, "spectra.stage.analyze", _stage_attrs(ctx, "analyze")) as stage_span:
        if _phase3_eligible(ctx):
            analysis = await _run_analyze_stage_with_cache(ctx, plan_output, state)
        else:
            prompts = _build_specialist_prompts(ctx, plan_output, state)
            analysis = await _execute_specialists(ctx, prompts, state.cost_gate)
            state.analyzed_roles = frozenset(o.agent_role for o in analysis.successes)
        if state.cost_gate and state.cost_gate.stop:
            analysis = replace(analysis, is_degraded=True)
        _emit_per_agent_spans(ctx, analysis)
        stage_span.set_attribute("agent.success_count", len(analysis.successes))
        stage_span.set_attribute("agent.failure_count", len(analysis.failed_roles))
    _track_outputs(state, analysis.successes)
    _notify(ctx.observer, "on_stage_complete", "ANALYZE", "Analysis complete")
    _log_budget_warning(state)
    return analysis


def _abort_if_all_failed(analysis: _AnalysisResult) -> None:
    """Raise SPEC-007 when no specialist finished: there is nothing to grade.

    A report built from zero outputs has no findings, so it would pass every
    severity gate.
    """
    if analysis.successes or not analysis.failed_roles:
        return
    count = len(analysis.failed_roles)
    raise AgentError(replace(ERRORS["SPEC-007"], message=f"all {count} specialist agents failed: no grade, no report"))


def _abort_if_nothing_counts(analysis: _AnalysisResult, overrides: Mapping[Dimension, float]) -> None:
    """Raise SPEC-007 when the policy gives no weight to any dimension that finished.

    The score would be 0, an F, whatever the agents found.
    """
    if sum(_compute_active_weights(analysis.failed_roles, overrides).values()) > 0:
        return
    detail = "no agent finished that the policy gives a weight: no grade, no report"
    raise AgentError(replace(ERRORS["SPEC-007"], message=detail))


def _emit_per_agent_spans(ctx: PipelineContext, analysis: _AnalysisResult) -> None:
    """Open one ``spectra.agent.{role}`` span per specialist outcome.

    Spans are emitted post-hoc rather than wrapping each ``agent.run``
    so the existing parallel ``asyncio.gather`` semantics are
    preserved. The span carries the same cost / token attributes that
    show up on the report — one source of truth (``estimate_cost``).
    """
    for output in analysis.successes:
        attrs: dict[str, str | int | float | bool] = {"agent.role": output.agent_role, "spectra.team": ctx.team}
        with safe_span(ctx.tracer, f"spectra.agent.{output.agent_role}", attrs) as span:
            _stamp_agent_attrs(span, output, ctx.team)
            span.set_attribute("agent.outcome", "success")
    for role in analysis.failed_roles:
        attrs = {"agent.role": role, "spectra.team": ctx.team}
        with safe_span(ctx.tracer, f"spectra.agent.{role}", attrs) as span:
            span.set_attribute("agent.outcome", "failure")


def _phase3_eligible(ctx: PipelineContext) -> bool:
    """True when per-batch caching can run (cache + git both wired)."""
    return ctx.cache_port is not None and ctx.git_port is not None and not ctx.force_cache_bypass


def _build_specialist_prompts(
    ctx: PipelineContext,
    plan_output: AgentOutput,
    state: _PipelineState,
) -> dict[AgentRole, str]:
    """Assemble prompt strings for each specialist.

    ADR-011 §3: also runs the regex pre-flight scanner over any pre-read
    source files and records the flagged paths on ``state``. Findings
    from this pass flow into the CritiqueAgent as structured evidence;
    file content is never modified or stripped.
    """
    _record_injection_preflight(state)
    source_ctx = _build_source_context(state.source_files)
    areas = _parse_focus_areas(plan_output.raw_response)
    return {
        s.role: _specialist_prompt(ctx.codebase.file_tree, [a for a in areas if a.role == s.role], source_ctx)
        for s in ctx.specialists
    }


def _specialist_prompt(full_tree: tuple[str, ...], areas: list[_FocusArea], source_ctx: str) -> str:
    """Join the file tree, the plan's focus for these areas, and the source code."""
    files = {f for area in areas for f in area.files}
    parts = [_filtered_tree(full_tree, "\n".join(full_tree), files), *map(_focus_text, areas), source_ctx]
    return "\n\n".join(p for p in parts if p)


def _record_injection_preflight(state: _PipelineState) -> None:
    """Run the synchronous regex scanner and record flagged paths on state.

    No-op when source files have not been resolved yet (pre-Phase-3
    paths or stub git ports). Bounded ≤200ms on 10MB by contract.
    """
    if not state.source_files:
        return
    state.flagged_files = scan_files_for_injection(state.source_files)


def _filtered_tree(
    full_tree: tuple[str, ...],
    full_tree_text: str,
    agent_file_set: set[str] | None,
) -> str:
    """Return filtered file tree for an agent, or full tree if no filter."""
    if not agent_file_set:
        return full_tree_text
    return "\n".join(f for f in full_tree if f in agent_file_set)


def _log_budget_warning(state: _PipelineState) -> None:
    """Warn if token budget is exhausted after analysis."""
    remaining = check_budget_remaining(state.budget, state.tokens_used)
    if remaining == 0:
        _log.warning("SPEC-004: Token budget exhausted after analysis")


# ── Phase 3: per-batch cache integration ──────────────────────


async def _run_analyze_stage_with_cache(
    ctx: PipelineContext,
    plan_output: AgentOutput,
    state: _PipelineState,
) -> _AnalysisResult:
    """ANALYZE stage that consults + writes the per-batch cache."""
    file_hashes = await _hash_planned_files(ctx, plan_output) | _hash_sources(state.source_files)
    batches = build_batch_prompts(ctx, plan_output, state, file_hashes)
    await _warm_batches(ctx, batches)
    cached_per_role, fresh_per_role = _split_batches_by_cache(ctx, batches)
    fresh_results = await _run_fresh_batches(ctx, fresh_per_role, state.cost_gate)
    _persist_fresh_batches(ctx, fresh_per_role, fresh_results)
    analysis = _assemble_phase3_result(ctx, cached_per_role, fresh_results)
    state.analyzed_roles = frozenset(o.agent_role for o in analysis.successes if batches.get(o.agent_role))
    _notify_agent_failures(ctx.observer, analysis.results, [s.role for s in ctx.specialists])
    return analysis


async def _run_fresh_batches(
    ctx: PipelineContext,
    fresh_per_role: dict[AgentRole, list[BatchPrompt]],
    gate: CostGate | None,
) -> dict[AgentRole, AgentOutput | Exception]:
    """Run the uncached batches: all in parallel, or one at a time under a cap."""
    if gate is None:
        return await run_specialists_batched(
            ctx.specialists,
            fresh_per_role,
            timeout_seconds=ctx.agent_timeout_seconds,
            rate_coordinator=ctx.rate_coordinator,
        )

    async def _run_one(agent: MeteredAgent) -> AgentOutput | Exception:
        return await _run_batches_within_cap(ctx, agent, fresh_per_role.get(agent.role, []))

    prompts = {role: [b.prompt_text for b in batches] for role, batches in fresh_per_role.items()}
    return await run_specialists_with_budget(ctx.specialists, prompts, _run_one, gate=gate)


async def _run_batches_within_cap(
    ctx: PipelineContext,
    agent: MeteredAgent,
    batches: list[BatchPrompt],
) -> AgentOutput | Exception:
    """Run one specialist's batches in turn, checking the cap before each.

    A specialist stopped halfway counts as not run, because half a dimension
    must not be graded as a whole one. Its finished batches go to the cache
    and their usage stays in the report's totals.
    """
    outputs: list[AgentOutput] = []
    for i, batch in enumerate(batches):
        # The caller admitted all batches together, so the first one may start.
        if i and not agent.gate.admit(agent.role, [b.prompt_text for b in batches[i:]]):
            _persist_fresh_batches(ctx, {agent.role: batches[:i]}, {agent.role: merge_batches(agent.role, [*outputs])})
            return agent.gate.set_aside(outputs, agent.gate.error())
        done = await run_specialists_batched(
            [agent],
            {agent.role: [batch]},
            timeout_seconds=ctx.agent_timeout_seconds,
            rate_coordinator=ctx.rate_coordinator,
        )
        result = done[agent.role]
        if isinstance(result, Exception):
            return agent.gate.set_aside(outputs, result)
        outputs.append(result)
    return merge_batches(agent.role, [*outputs])


async def _hash_planned_files(
    ctx: PipelineContext,
    plan_output: AgentOutput,
) -> dict[str, str]:
    """Hash every file mentioned in the MetaPrompter plan."""
    if ctx.git_port is None:
        return {}
    # The plan is model output: a path outside the filtered tree is never read.
    paths = sorted(_extract_plan_files(plan_output.raw_response) & set(ctx.codebase.file_tree))
    return await compute_file_hashes(ctx.git_port, ctx.codebase, paths)


def _split_batches_by_cache(
    ctx: PipelineContext,
    batches: dict[AgentRole, list[BatchPrompt]],
) -> tuple[dict[AgentRole, tuple[Finding, ...]], dict[AgentRole, list[BatchPrompt]]]:
    """Partition each agent's batches into cached findings + fresh batches."""
    if ctx.cache_port is None:
        return {}, batches
    cached_per_role: dict[AgentRole, tuple[Finding, ...]] = {}
    fresh_per_role: dict[AgentRole, list[BatchPrompt]] = {}
    for spec in ctx.specialists:
        role_batches = batches.get(spec.role, [])
        dim = _role_to_dimension(spec.role)
        cached, fresh = partition_by_cache(
            role_batches,
            ctx.cache_port,
            CacheScope(dim, _config_version_for(ctx, spec.role)),
        )
        cached_per_role[spec.role] = cached
        fresh_per_role[spec.role] = fresh
        hits = len(role_batches) - len(fresh)
        _notify(ctx.observer, "on_cache_lookup", dim, hits, len(role_batches))
    return cached_per_role, fresh_per_role


def _persist_fresh_batches(
    ctx: PipelineContext,
    fresh_per_role: dict[AgentRole, list[BatchPrompt]],
    fresh_results: dict[AgentRole, AgentOutput | Exception],
) -> None:
    """Write each successful agent's fresh-batch findings to the cache."""
    if ctx.cache_port is None:
        return
    for role, result in fresh_results.items():
        if isinstance(result, Exception):
            continue
        by_batch = split_findings_by_batch(fresh_per_role.get(role, []), result.findings)
        if by_batch is None:
            _log.debug("Batch cache write skipped for %s: a finding is outside every batch", role)
            continue
        for batch_id, findings in by_batch.items():
            _write_batch_findings(ctx, role, batch_id, findings)


def _write_batch_findings(
    ctx: PipelineContext,
    role: AgentRole,
    batch_id: str,
    findings: tuple[Finding, ...],
) -> None:
    """Persist a single batch's findings under its composite key."""
    key = _build_batch_cache_key(ctx, role, batch_id)
    if ctx.cache_port is None or key is None:
        return
    port = ctx.cache_port
    _cache_or(None, lambda: port.put_batch_findings(key, findings))


def _assemble_phase3_result(
    ctx: PipelineContext,
    cached_per_role: dict[AgentRole, tuple[Finding, ...]],
    fresh_results: dict[AgentRole, AgentOutput | Exception],
) -> _AnalysisResult:
    """Merge cached + fresh outputs into the standard _AnalysisResult shape."""
    successes: list[AgentOutput] = []
    failed_roles: list[AgentRole] = []
    ordered: list[AgentOutput | Exception] = []
    for spec in ctx.specialists:
        result = fresh_results.get(spec.role)
        merged = _merge_with_cache(spec.role, cached_per_role.get(spec.role, ()), result)
        ordered.append(merged)
        if isinstance(merged, Exception):
            failed_roles.append(spec.role)
        else:
            successes.append(merged)
    is_degraded = len(failed_roles) >= 2
    return _AnalysisResult(ordered, failed_roles, is_degraded, successes)


def _merge_with_cache(
    role: AgentRole,
    cached: tuple[Finding, ...],
    fresh: AgentOutput | Exception | None,
) -> AgentOutput | Exception:
    """Combine cached findings with the fresh AgentOutput for one role."""
    if isinstance(fresh, Exception):
        return fresh
    if fresh is None:
        return AgentOutput(
            agent_role=role,
            findings=cached,
            tokens_used=0,
            duration_seconds=0.0,
            raw_response="{}",
        )
    combined = tuple(cached) + tuple(fresh.findings)
    return fresh.model_copy(update={"findings": combined})


def _build_batch_cache_key(
    ctx: PipelineContext,
    role: AgentRole,
    batch_id: str,
) -> BatchCacheKey | None:
    """Compose the BatchCacheKey for a (role, batch) pair, or None if unbound."""
    if ctx.cache_port is None:
        return None
    key = ctx.cache_port.batch_key_for(batch_id, _role_to_dimension(role))
    return _with_config_version(key, _config_version_for(ctx, role))


def _config_version_for(ctx: PipelineContext, role: AgentRole) -> str:
    """Return the role's ``model@effort`` key component (empty when unbound)."""
    config = (ctx.agent_configs or {}).get(role)
    return "" if config is None else agent_config_version(config)


def _with_config_version(key: BatchCacheKey | None, config_version: str) -> BatchCacheKey | None:
    """Add the role's model + effort to a batch key; no-op when either is absent."""
    if key is None or not config_version:
        return key
    return key.model_copy(update={"model_version": f"{key.model_version}|{config_version}"})


# ── Phase 3 public helpers (used by use case + tests) ─────────


async def compute_file_hashes(
    git_port: GitPort,
    codebase: Codebase,
    paths: list[str],
) -> dict[str, str]:
    """Return ``{path: blake2b(file_bytes, digest_size=16)}`` for each path."""
    out: dict[str, str] = {}
    for path in paths:
        try:
            content = await git_port.read_file(codebase.local_path, path)
        except (ValueError, OSError):
            continue
        out[path] = _hash_bytes(content)
    return out


def _hash_sources(source_files: Mapping[str, str] | None) -> dict[str, str]:
    """Hash the text already read for the agents.

    These win over a fresh read of the same path: a local file saved after
    ingest must not put findings about the old text under the new text's key.
    """
    return {path: _hash_bytes(content) for path, content in (source_files or {}).items()}


def _hash_bytes(content: str) -> str:
    """Stable per-file hash used as input to ``batch_id`` derivation."""
    return blake2b(content.encode("utf-8"), digest_size=16).hexdigest()


def build_batch_prompts(
    ctx: PipelineContext,
    plan_output: AgentOutput,
    state: _PipelineState,
    file_hashes: dict[str, str],
) -> dict[AgentRole, list[BatchPrompt]]:
    """Build one BatchPrompt per ``focus_area`` per specialist.

    Falls back to one batch per dimension when MetaPrompter returns
    no ``focus_areas`` — preserving Phase 2 behavior for sparse plans.
    """
    batches = _fallback_one_batch_per_dim(ctx, plan_output, state)
    batches.update(_focus_area_batches(ctx, plan_output, state, file_hashes))
    return batches


@dataclass(frozen=True)
class _FocusArea:
    """One ``focus_areas`` entry of the MetaPrompter plan."""

    role: AgentRole
    files: tuple[str, ...]
    concerns: tuple[str, ...]


def _raw_focus_areas(raw_plan: str) -> list[dict[str, object]]:
    """Return the plan's ``focus_areas`` objects, or [] when it is malformed."""
    try:
        plan = json.loads(strip_code_fence(raw_plan))
    except (json.JSONDecodeError, IndexError):
        return []
    areas = _as_list(plan.get("focus_areas")) if isinstance(plan, dict) else []
    return [area for area in areas if isinstance(area, dict)]


def _parse_focus_areas(raw_plan: str) -> list[_FocusArea]:
    """Read each area assigned to a known specialist; skip empty ones."""
    areas: list[_FocusArea] = []
    for area in _raw_focus_areas(raw_plan):
        if area.get("agent") not in get_args(AgentRole):
            continue
        files = tuple(str(f) for f in _as_list(area.get("files")))
        concerns = tuple(str(c) for c in _as_list(area.get("concerns")))
        if files or concerns:
            areas.append(_FocusArea(cast("AgentRole", area["agent"]), files, concerns))
    return areas


def _fallback_one_batch_per_dim(
    ctx: PipelineContext,
    plan_output: AgentOutput,
    state: _PipelineState,
) -> dict[AgentRole, list[BatchPrompt]]:
    """One whole-repo batch per specialist.

    Used for every specialist the plan gives no files to: skipping it would
    report its dimension as clean although nobody looked.
    """
    string_prompts = _build_specialist_prompts(ctx, plan_output, state)
    out: dict[AgentRole, list[BatchPrompt]] = {}
    for role, prompt in string_prompts.items():
        out[role] = [
            BatchPrompt(
                batch_id=prompt_signature(role, prompt),
                file_paths=ctx.codebase.file_tree,
                file_hashes=(),
                prompt_text=prompt,
            )
        ]
    return out


def _focus_area_batches(
    ctx: PipelineContext,
    plan_output: AgentOutput,
    state: _PipelineState,
    file_hashes: dict[str, str],
) -> dict[AgentRole, list[BatchPrompt]]:
    """Build one BatchPrompt per focus area, each with its own files and concerns."""
    wired = {spec.role for spec in ctx.specialists}
    out: dict[AgentRole, list[BatchPrompt]] = {}
    for area in _parse_focus_areas(plan_output.raw_response):
        if area.role in wired and area.files:
            source_ctx = _build_source_context(_sources_for(area, state))
            prompt = _specialist_prompt(ctx.codebase.file_tree, [area], source_ctx)
            out.setdefault(area.role, []).append(_make_batch_prompt(area, prompt, file_hashes))
    return out


def _sources_for(area: _FocusArea, state: _PipelineState) -> dict[str, str]:
    """Leave out the files that were read only because another area asked for them.

    The cache key of this area's batch would not notice when such a file changes.
    """
    left_out = state.planned_only - set(area.files)
    return {path: text for path, text in (state.source_files or {}).items() if path not in left_out}


def _make_batch_prompt(
    area: _FocusArea,
    base_prompt: str,
    file_hashes: dict[str, str],
) -> BatchPrompt:
    """Build a single BatchPrompt with deterministic batch_id.

    Some files reach a specialist even when the plan leaves them out of the
    area, so their text is part of the id too: deploy and CI files for every
    role, and the README for documentation, which compares it with the code.
    """
    hashes = tuple(file_hashes.get(p, "") for p in area.files)
    pairs = list(zip(area.files, hashes, strict=True))
    extra = [p for p in file_hashes if is_ops_file(p) or (area.role == "documentation" and is_root_readme(p))]
    pairs += [(p, file_hashes[p]) for p in extra if p not in area.files]
    return BatchPrompt(
        batch_id=batch_signature(pairs),
        file_paths=area.files,
        file_hashes=hashes,
        prompt_text=base_prompt,
    )


@dataclass(frozen=True)
class CacheScope:
    """Which specialist's entries a lookup may use.

    Attributes:
        dimension: Dimension the specialist reports on.
        config_version: Its ``model@effort``; findings cached under
            different settings miss. Empty when no configs are wired.
    """

    dimension: Dimension
    config_version: str = ""


def _lookup_batch(cache: CachePort, key: BatchCacheKey | None) -> tuple[Finding, ...] | None:
    """Return the cached findings, or ``None`` on a miss or a cache error."""
    return None if key is None else _cache_or(None, lambda: cache.get_batch_findings(key))


def _record_hit(cache: CachePort, dimension: Dimension, batch_id: str, *, hit: bool) -> None:
    """Record a lookup; losing the statistic never affects the run."""
    _cache_or(None, lambda: cache.record_hit(dimension, batch_id, hit))


def partition_by_cache(
    batch_prompts: list[BatchPrompt],
    cache: CachePort,
    scope: CacheScope,
) -> tuple[tuple[Finding, ...], list[BatchPrompt]]:
    """Split batches into cached findings + fresh batches needing a specialist call."""
    cached: list[Finding] = []
    fresh: list[BatchPrompt] = []
    for batch in batch_prompts:
        key = _with_config_version(cache.batch_key_for(batch.batch_id, scope.dimension), scope.config_version)
        result = _lookup_batch(cache, key)
        _record_hit(cache, scope.dimension, batch.batch_id, hit=result is not None)
        if result is None:
            fresh.append(batch)
        else:
            cached.extend(result)
    return tuple(cached), fresh


# ── Stage 4: MERGE ────────────────────────────────────────────


def _run_merge_stage(
    state: _PipelineState,
    ctx: PipelineContext,
) -> tuple[Finding, ...]:
    """Merge, deduplicate, and validate findings."""
    unique = _merge_findings(_require_analysis(state).successes)
    return _validate_finding_paths(unique, ctx.codebase.file_tree)


# ── Stage 5: CRITIQUE ────────────────────────────────────────


async def _run_critique_pipeline(
    ctx: PipelineContext,
    findings: tuple[Finding, ...],
    state: _PipelineState,
) -> _StageOutput:
    """Run critique if eligible, return findings and insights."""
    remaining = check_budget_remaining(state.budget, state.tokens_used)
    eligible = _should_run_critique(
        ctx.request,
        _require_analysis(state).is_degraded,
        ctx.critique_agent,
        remaining,
    )
    if _cap_blocks_critique(ctx, findings, state) or not eligible:
        return _StageOutput(findings, ())
    if ctx.critique_agent is None:
        msg = "critique_agent must not be None when critique is enabled"
        raise RuntimeError(msg)
    return await _execute_critique(ctx, findings, state)


def _cap_blocks_critique(
    ctx: PipelineContext,
    findings: tuple[Finding, ...],
    state: _PipelineState,
) -> bool:
    """True when a cost cap rules the critique out; notes it as skipped."""
    gate = state.cost_gate
    if gate is None or ctx.critique_agent is None or ctx.request.quick:
        return False
    if gate.stop is not None:
        gate.skip("critique")
        return True
    if _require_analysis(state).is_degraded:
        return False
    return not gate.admit("critique", [_build_critique_input(findings, state.flagged_files)])


async def _execute_critique(
    ctx: PipelineContext,
    findings: tuple[Finding, ...],
    state: _PipelineState,
) -> _StageOutput:
    """Execute CritiqueAgent, fold compromised findings, and assemble result."""
    critique_agent = ctx.critique_agent
    if critique_agent is None:
        msg = "critique_agent must not be None when executing critique"
        raise RuntimeError(msg)
    if state.cost_gate:
        critique_agent = MeteredAgent(critique_agent, state.cost_gate)
    _notify(ctx.observer, "on_stage_start", "CRITIQUE", "Validating findings")
    await gate_rate(ctx.rate_coordinator)
    with safe_span(ctx.tracer, "spectra.stage.critique", _stage_attrs(ctx, "critique")) as span:
        filtered, insights, out = await _run_critique_stage(
            critique_agent,
            findings,
            ctx.observer,
            state.flagged_files,
        )
        if out is not None:
            _stamp_agent_attrs(span, out, ctx.team)
        else:
            span.set_attribute("agent.outcome", "failure")
    compromised = _extract_compromised_findings(out.raw_response if out is not None else "")
    final_findings = filtered + compromised
    readable = out is not None and _parse_critique_json(out.raw_response) is not None
    state.critique_outcome = "ok" if readable else "failed"
    if out is not None:
        _track_output(state, out)
    _notify(ctx.observer, "on_stage_complete", "CRITIQUE", "Critique complete")
    return _StageOutput(final_findings, insights, is_compromised=bool(compromised))


# ── Stage 6: REPORT ──────────────────────────────────────────


def _build_report(
    ctx: PipelineContext,
    state: _PipelineState,
    output: _StageOutput,
    *,
    waived_count: int = 0,
    expired_count: int = 0,
) -> AnalysisReport:
    """Compute scores and assemble the final report.

    Args:
        ctx: Pipeline context.
        state: Mutable accumulator with agent outputs + analysis result.
        output: Final-stage output with findings + insights.
        waived_count: How many findings were suppressed by waivers/pragmas.
        expired_count: How many waivers were past ``expires_at``.
    """
    weights = _compute_active_weights(_require_analysis(state).failed_roles, ctx.weight_overrides)
    score_card = _compute_scorecard(output.findings, weights, state.agent_outputs)
    meta = _report_metadata(ctx, state)
    return AnalysisReport(
        repo_url=ctx.request.repo_url,
        repo_name=ctx.codebase.repo_name,
        score_card=score_card,
        findings=output.findings,
        analysis_duration_seconds=meta.duration,
        total_tokens_used=meta.tokens,
        total_cost_usd=meta.cost,
        cost_saved_usd=meta.cost_saved,
        agents_used=meta.agents,
        is_degraded=meta.is_degraded,
        degraded_dimensions=meta.degraded_dims,
        cross_cutting_insights=output.insights,
        hallucination_removed_count=meta.hallucinations,
        is_compromised=output.is_compromised,
        validation_status=_resolve_validation_status(ctx, state),
        cost_stop=state.cost_gate.stop if state.cost_gate else None,
        waived_finding_count=waived_count,
        expired_waiver_count=expired_count,
    )


def _resolve_validation_status(ctx: PipelineContext, state: _PipelineState) -> ValidationStatus:
    """Q2 #20: derive the trust stamp from the request and wired agents.

    - ``--quick`` is the more user-facing label so it wins over a missing
      critique agent (the composition root sets ``critique_agent=None``
      whenever ``--quick`` is passed).
    - ``validated`` only when the critique ran and its verdict was readable.
    - Anything else (no agent, skipped, failed, cost cap reached) is ``critique-skipped``.
    """
    if ctx.request.quick:
        return "non-validated:quick-mode"
    return "validated" if state.critique_outcome == "ok" else "non-validated:critique-skipped"


def _report_metadata(
    ctx: PipelineContext,
    state: _PipelineState,
) -> _ReportMeta:
    """Compute all derived metadata for the report."""
    analysis = _require_analysis(state)
    unused = state.cost_gate.paid_but_unused if state.cost_gate else ()
    outputs = (*state.agent_outputs, *unused)
    return _ReportMeta(
        duration=round(time.monotonic() - state.start_time, 2),
        tokens=state.tokens_used + sum(o.tokens_used for o in unused),
        cost=estimate_cost(outputs),
        cost_saved=estimate_cache_savings(outputs),
        agents=_active_agents(ctx.specialists, analysis),
        is_degraded=analysis.is_degraded,
        degraded_dims=_degraded_dims(analysis.failed_roles),
        hallucinations=_hallucination_count(
            analysis.successes,
            ctx.codebase,
        ),
    )


def _active_agents(
    specialists: list[AnalysisAgent],
    analysis: _AnalysisResult,
) -> tuple[AgentRole, ...]:
    """Return roles of specialists that succeeded."""
    return tuple(s.role for s in specialists if s.role not in analysis.failed_roles)


def _degraded_dims(
    failed_roles: list[AgentRole],
) -> tuple[Dimension, ...]:
    """Map failed roles to their dimensions."""
    return tuple(_role_to_dimension(r) for r in failed_roles)


def _hallucination_count(
    successes: list[AgentOutput],
    codebase: Codebase,
) -> int:
    """Count findings removed by path validation."""
    merged = _merge_findings(successes)
    validated = _validate_finding_paths(merged, codebase.file_tree)
    return len(merged) - len(validated)


# ── State tracking helpers ───────────────────────────────────


def _track_output(state: _PipelineState, output: AgentOutput) -> None:
    """Record a single agent output in the pipeline state."""
    state.agent_outputs.append(output)
    state.tokens_used += output.tokens_used


def _track_outputs(
    state: _PipelineState,
    outputs: list[AgentOutput],
) -> None:
    """Record multiple agent outputs in the pipeline state."""
    for output in outputs:
        _track_output(state, output)


# ── Specialist execution ─────────────────────────────────────


async def _execute_specialists(
    ctx: PipelineContext,
    prompts: dict[AgentRole, str],
    gate: CostGate | None = None,
) -> _AnalysisResult:
    """Run specialists and evaluate results.

    Routes to ``run_specialists_with_budget`` when SPEC-014 is wired
    (sequential, gated execution) or to ``run_specialists`` for the
    standard parallel path.
    """
    specialists = ctx.specialists
    observer = ctx.observer
    roles = [s.role for s in specialists]
    _notify_agent_starts(observer, roles)
    results = await _dispatch_specialists(ctx, prompts, gate)
    successes, failed_roles, pipe_state = evaluate_results(
        results,
        roles,
    )
    _notify_agent_results(observer, results, roles)
    capped = {role for role, r in zip(roles, results, strict=True) if isinstance(r, BudgetExceededError)}
    _log_spec007_if_needed([role for role in failed_roles if role not in capped])
    return _AnalysisResult(
        results,
        failed_roles,
        pipe_state == "degraded",
        successes,
    )


async def _dispatch_specialists(
    ctx: PipelineContext,
    prompts: dict[AgentRole, str],
    gate: CostGate | None,
) -> list[AgentOutput | Exception]:
    """Pick the parallel or budget-gated executor based on context."""

    async def _run(agents: list[AnalysisAgent]) -> list[AgentOutput | Exception]:
        return await run_specialists(
            agents,
            prompts,
            timeout_seconds=ctx.agent_timeout_seconds,
            rate_coordinator=ctx.rate_coordinator,
        )

    async def _run_one(agent: AnalysisAgent) -> AgentOutput | Exception:
        return (await _run([agent]))[0]

    if gate is None:
        return await _run(ctx.specialists)
    by_role = {role: [prompt] for role, prompt in prompts.items()}
    results = await run_specialists_with_budget(ctx.specialists, by_role, _run_one, gate=gate)
    return [results[s.role] for s in ctx.specialists]


def _notify_agent_starts(
    observer: ProgressObserver | None,
    roles: list[AgentRole],
) -> None:
    """Send on_agent_start for each role."""
    for role in roles:
        _notify(observer, "on_agent_start", role)


def _notify_agent_results(
    observer: ProgressObserver | None,
    results: list[AgentOutput | Exception],
    roles: list[AgentRole],
) -> None:
    """Notify observer of each agent's success or failure."""
    _notify_agent_failures(observer, results, roles)
    for result, role in zip(results, roles, strict=True):
        if not isinstance(result, Exception):
            _notify(
                observer,
                "on_agent_success",
                role,
                result.duration_seconds,
            )


def _notify_agent_failures(
    observer: ProgressObserver | None,
    results: list[AgentOutput | Exception],
    roles: list[AgentRole],
) -> None:
    """Tell the observer why each failed agent failed."""
    for result, role in zip(results, roles, strict=True):
        if isinstance(result, Exception):
            # asyncio.wait_for raises TimeoutError with an empty message.
            _notify(observer, "on_agent_failure", role, str(result) or type(result).__name__)


def _log_spec007_if_needed(
    failed_roles: list[AgentRole],
) -> None:
    """Log SPEC-007 warning when 2+ agents failed."""
    if len(failed_roles) < 2:
        return
    spec007 = ERRORS["SPEC-007"]
    _log.warning(
        "%s: %s — failed: %s",
        spec007.code,
        spec007.message,
        failed_roles,
    )


# ── Stage helpers ─────────────────────────────────────────────


def _extract_token_allocations(
    raw_plan: str,
) -> dict[str, int] | None:
    """Pull token_allocation map from MetaPrompter plan JSON."""
    try:
        plan = json.loads(strip_code_fence(raw_plan))
    except (json.JSONDecodeError, IndexError):
        return None
    allocs = plan.get("token_allocation") if isinstance(plan, dict) else None
    if not isinstance(allocs, dict):
        return None
    valid = {
        str(dim): int(share)
        for dim, share in allocs.items()
        if isinstance(share, (int, float)) and math.isfinite(share) and share > 0
    }
    return valid or None


async def _read_planned_files(
    git_port: GitPort,
    codebase: Codebase,
    paths: list[str],
) -> dict[str, str]:
    """Read the files the MetaPrompter plan recommends, skipping unreadable ones."""
    source: dict[str, str] = {}
    for path in paths:
        try:
            source[path] = await git_port.read_file(
                codebase.local_path,
                path,
            )
        except (ValueError, OSError):
            continue
    return source


def _merge_findings(
    successes: list[AgentOutput],
) -> tuple[Finding, ...]:
    """Collect and deduplicate findings from all successful agents.

    Args:
        successes: Agent outputs that completed without error.

    Returns:
        Deduplicated findings preserving first-seen order.
    """
    # O(n) collection: extend is amortized O(1) per finding
    all_findings: list[Finding] = []
    for output in successes:
        all_findings.extend(output.findings)
    return _with_unique_ids(_keep_most_severe(all_findings))


def _keep_most_severe(findings: list[Finding]) -> tuple[Finding, ...]:
    """Collapse findings of one rule on one line into the most severe.

    Keeping the first would let a low finding hide a critical one from the
    gates. Another rule on that line stays, since a policy may forbid it.
    Order follows each location's first appearance.
    """
    best: dict[tuple[str, int, Dimension, str], Finding] = {}
    for finding in findings:
        key = (finding.location.file_path, finding.location.line_start, finding.dimension, finding.rule_id)
        kept = best.get(key)
        if kept is None or SEVERITY_RANK[finding.severity] > SEVERITY_RANK[kept.severity]:
            best[key] = finding
    return tuple(best.values())


def _with_unique_ids(findings: tuple[Finding, ...]) -> tuple[Finding, ...]:
    """Renumber findings whose id is already taken.

    Ids restart at 000 on every call, and one specialist makes a call per
    focus area. The critique rejects and re-grades by id, so a shared id
    would hit the wrong finding too.
    """
    taken = {f.id for f in findings}
    seen: set[str] = set()
    out: list[Finding] = []
    for finding in findings:
        fid, number = finding.id, len(findings)
        while fid in seen or (fid != finding.id and fid in taken):
            fid, number = f"{finding.id.rsplit('-', 1)[0]}-{number:03d}", number + 1
        seen.add(fid)
        out.append(finding if fid == finding.id else finding.model_copy(update={"id": fid}))
    return tuple(out)


def _validate_finding_paths(
    findings: tuple[Finding, ...],
    file_tree: tuple[str, ...],
) -> tuple[Finding, ...]:
    """Remove findings that reference files not in the repo."""
    # Convert to set once for O(1) membership tests (vs O(n) per lookup)
    file_set = set(file_tree)
    return tuple(f for f in findings if _is_valid_path(f, file_set))


def _is_valid_path(finding: Finding, file_set: set[str]) -> bool:
    """Check whether a finding references a real file."""
    path = finding.location.file_path
    if not path or path in file_set:
        return True
    suffix = f"/{path}"
    if any(ft.endswith(suffix) for ft in file_set):
        return True
    _log.warning("Finding dropped: it names a file that does not exist: %s", sanitize_untrusted(path, limit=200))
    return False


def _should_run_critique(
    request: AnalysisRequest,
    is_degraded: bool,
    critique_agent: AnalysisAgent | None,
    remaining_tokens: int,
) -> bool:
    """Determine whether the critique stage should run."""
    if request.quick or is_degraded or critique_agent is None:
        return False
    return remaining_tokens != 0


async def _run_critique_stage(
    critique_agent: AnalysisAgent,
    findings: tuple[Finding, ...],
    observer: ProgressObserver | None,
    flagged_files: tuple[str, ...] = (),
) -> tuple[tuple[Finding, ...], tuple[str, ...], AgentOutput | None]:
    """Run CritiqueAgent; return filtered findings + insights.

    ``flagged_files`` (ADR-011 §3) flows in as structured evidence the
    CritiqueAgent uses for its adversarial-input check (ADR-011 §2).
    """
    _notify(observer, "on_agent_start", "critique")
    critique_input = _build_critique_input(findings, flagged_files)
    try:
        critique_output = await critique_agent.run(critique_input)
    except Exception as exc:
        return _handle_critique_failure(observer, findings, exc)

    _notify(
        observer,
        "on_agent_success",
        "critique",
        critique_output.duration_seconds,
    )
    filtered = _apply_critique(findings, critique_output.raw_response)
    insights = _extract_cross_cutting_insights(
        critique_output.raw_response,
    )
    return filtered, insights, critique_output


def _extract_compromised_findings(raw_critique: str) -> tuple[Finding, ...]:
    """Build SPEC-PROMPT-INJECTION-DETECTED Findings from critique output.

    ADR-011 §2: the CritiqueAgent appends an entry to
    ``compromised_findings`` when it detects a prompt-injection attempt.
    Each entry is materialised as a critical security Finding with the
    sentinel ``rule_id`` so the orchestrator and downstream consumers
    (CI gates, report banners) can react.
    """
    parsed = _parse_critique_json(raw_critique)
    if parsed is None:
        return ()
    raw_entries = parsed.get("compromised_findings", [])
    if not isinstance(raw_entries, list):
        return ()
    return tuple(
        _build_compromised_finding(entry, idx) for idx, entry in enumerate(raw_entries) if isinstance(entry, dict)
    )


def _build_compromised_finding(entry: dict[str, object], idx: int) -> Finding:
    """Materialise one compromised_findings entry into a Finding."""
    return Finding(
        id=f"INJ-{idx:03d}",
        dimension="security",
        severity="critical",
        title=str(entry.get("title", "Prompt-injection attempt detected")),
        description=str(entry.get("description", "")),
        location=FileLocation(
            file_path=str(entry.get("file_path", "")),
            line_start=_coerce_line_start(entry.get("line_start", 1)),
        ),
        recommendation=str(entry.get("recommendation", "Quarantine PR; manual review required")),
        agent_role="critique",
        confidence=1.0,
        validated_by_critique=True,
        rule_id=INJECTION_RULE_ID,
    )


def _coerce_line_start(value: object) -> int:
    """Coerce a JSON-sourced line number to a positive int (default 1)."""
    if isinstance(value, bool):
        return 1
    if isinstance(value, (int, float)):
        return max(int(value), 1) if math.isfinite(value) else 1
    if isinstance(value, str) and value.strip().isdecimal() and len(value) < 10:
        return int(value) or 1
    return 1


def _as_list(value: object) -> list[object]:
    """Return a JSON-sourced value as a list, or [] when it is not a list."""
    return value if isinstance(value, list) else []


def _build_critique_input(
    findings: tuple[Finding, ...],
    flagged_files: tuple[str, ...],
) -> str:
    """Compose the structured JSON payload sent to the CritiqueAgent.

    Always emits a ``flagged_files`` array (possibly empty) so the
    adversarial-check section in the system prompt has a stable shape
    to consume.
    """
    payload = {
        "findings": [f.model_dump() for f in findings],
        "flagged_files": list(flagged_files),
    }
    return json.dumps(payload, indent=2)


def _handle_critique_failure(
    observer: ProgressObserver | None,
    findings: tuple[Finding, ...],
    exc: Exception,
) -> tuple[tuple[Finding, ...], tuple[str, ...], None]:
    """Log SPEC-008 and return unmodified findings."""
    spec008 = ERRORS["SPEC-008"]
    _log.warning("%s: %s — cause: %s", spec008.code, spec008.message, exc)
    _notify(observer, "on_agent_failure", "critique", spec008.message)
    return findings, (), None


# ── Critique parsing ──────────────────────────────────────────


def _parse_critique_json(raw_critique: str) -> dict[str, object] | None:
    """Parse critique JSON, returning None on failure.

    Like the agent's own parser, it accepts text around the JSON object, so
    a verdict that passed validation there is not lost here.
    """
    text = strip_code_fence(raw_critique)
    for candidate in (text, text[text.find("{") : text.rfind("}") + 1]):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _apply_critique(
    findings: tuple[Finding, ...],
    raw_critique: str,
) -> tuple[Finding, ...]:
    """Filter findings and apply severity adjustments."""
    critique = _parse_critique_json(raw_critique)
    if critique is None:
        return findings
    validated = _reject_findings(findings, critique)
    return _apply_severity_adjustments(validated, critique)


def _reject_findings(
    findings: tuple[Finding, ...],
    critique: dict[str, object],
) -> tuple[Finding, ...]:
    """Remove findings flagged as rejected by the critique."""
    rejected_ids = _collect_rejected_ids(critique)
    return tuple(f for f in findings if f.id not in rejected_ids)


def _collect_rejected_ids(critique: dict[str, object]) -> set[str]:
    """Extract rejected finding IDs from critique payload."""
    ids: set[str] = set()
    for r in _as_list(critique.get("rejected_findings")):
        if isinstance(r, dict) and "id" in r:
            ids.add(str(r["id"]))
        elif isinstance(r, str):
            ids.add(r)
    return ids


def _apply_severity_adjustments(
    findings: tuple[Finding, ...],
    critique: dict[str, object],
) -> tuple[Finding, ...]:
    """Apply severity overrides from critique agent."""
    adj_map = _build_severity_map(critique)
    confirmed = _collect_confirmed_ids(critique)
    adjusted = (_adjust_finding(f, adj_map) for f in findings)
    return tuple(f.model_copy(update={"validated_by_critique": True}) if f.id in confirmed else f for f in adjusted)


def _collect_confirmed_ids(critique: dict[str, object]) -> set[str]:
    """Return the findings the critique checked and kept as they were."""
    return {
        str(entry["id"])
        for entry in _as_list(critique.get("validated_findings"))
        if isinstance(entry, dict) and "id" in entry and entry.get("validated") is True
    }


def _build_severity_map(critique: dict[str, object]) -> dict[str, str]:
    """Build finding_id -> adjusted_severity mapping.

    Accepts both ``finding_id`` and ``id`` keys to handle variations
    in CritiqueAgent output format.
    """
    result: dict[str, str] = {}
    for adj in _as_list(critique.get("severity_adjustments")):
        if not isinstance(adj, dict):
            continue
        fid = str(adj.get("finding_id") or adj.get("id", ""))
        new_sev = str(adj.get("adjusted_severity", ""))
        if fid and new_sev:
            result[fid] = new_sev
    return result


def _adjust_finding(
    finding: Finding,
    adj_map: dict[str, str],
) -> Finding:
    """Apply severity adjustment to a single finding.

    ``model_copy`` skips validation, and an unknown severity carries no
    penalty, so normalise here and keep the original when unrecognised.
    """
    if finding.id not in adj_map:
        return finding
    return finding.model_copy(
        update={
            "severity": coerce_severity(adj_map[finding.id], default=finding.severity),
            "validated_by_critique": True,
        },
    )


def _extract_cross_cutting_insights(
    raw_critique: str,
) -> tuple[str, ...]:
    """Pull cross-cutting insights from critique output."""
    critique = _parse_critique_json(raw_critique)
    if critique is None:
        return ()
    insights = critique.get("cross_cutting_insights", [])
    if isinstance(insights, list):
        return tuple(str(i) for i in insights if i)
    return ()


# ── Plan & source parsing ─────────────────────────────────────


def _focus_text(area: _FocusArea) -> str:
    """Describe one focus area to its specialist."""
    parts = [f"PLAN — Focus for {area.role}:"]
    if area.files:
        parts.append(f"  Files: {', '.join(area.files)}")
    if area.concerns:
        parts.append(f"  Concerns: {', '.join(area.concerns)}")
    return "\n".join(parts)


def _build_source_context(
    source_files: dict[str, str] | None,
) -> str:
    """Format source files into a single prompt section."""
    if not source_files:
        return ""
    parts = [
        "SOURCE CODE:",
        "(A selection. Other files in the tree exist but are not shown, so do not report them as missing or empty.)",
    ]
    for path, content in source_files.items():
        parts.append(f"--- {path} ---")
        parts.append(content)
    return "\n".join(parts)


def _extract_plan_files(raw_plan: str) -> set[str]:
    """Return every file path the plan recommends."""
    return {str(f) for area in _raw_focus_areas(raw_plan) for f in _as_list(area.get("files"))}


# ── Scoring ───────────────────────────────────────────────────


def _compute_scorecard(
    findings: tuple[Finding, ...],
    active_weights: dict[Dimension, float],
    agent_outputs: list[AgentOutput] | None = None,
) -> ScoreCard:
    """Build ScoreCard from findings + LLM scores."""
    llm_scores = _build_llm_score_map(agent_outputs)
    dimensions = _score_dimensions(
        findings,
        active_weights,
        llm_scores,
    )
    return _finalize_scorecard(dimensions, findings)


def _finalize_scorecard(
    dimensions: list[DimensionScore],
    findings: tuple[Finding, ...],
) -> ScoreCard:
    """Compute overall score and build the ScoreCard."""
    # Weights are rounded, so after an agent failure they can sum to just over 1.
    total_weight = sum(d.weight for d in dimensions) or 1.0
    # Grade the score that is shown: 94.97 is printed as 95.0, which is an A+.
    overall = round(sum(d.score * d.weight for d in dimensions) / total_weight, 1)
    return ScoreCard(
        overall_score=overall,
        overall_grade=score_to_grade(overall),
        dimensions=tuple(dimensions),
        total_findings=len(findings),
    )


def _compute_active_weights(
    failed_roles: list[AgentRole],
    overrides: Mapping[Dimension, float] | None = None,
) -> dict[Dimension, float]:
    """Return the weight of every dimension whose agent finished."""
    weights = DIMENSION_WEIGHTS | dict(overrides or {})
    return {dim: w for dim, w in weights.items() if _dimension_to_role(dim) not in failed_roles}


def _build_llm_score_map(
    agent_outputs: list[AgentOutput] | None,
) -> dict[Dimension, float]:
    """Extract LLM-assigned dimension scores from outputs."""
    scores: dict[Dimension, float] = {}
    if not agent_outputs:
        return scores
    for out in agent_outputs:
        if out.dimension_score is not None:
            dim = _role_to_dimension(out.agent_role)
            scores[dim] = out.dimension_score
    return scores


def _score_dimensions(
    findings: tuple[Finding, ...],
    active_weights: dict[Dimension, float],
    llm_scores: dict[Dimension, float],
) -> list[DimensionScore]:
    """Score each active dimension."""
    total = sum(active_weights.values()) or 1.0
    grouped = _group_findings_by_dimension(findings)
    dimensions: list[DimensionScore] = []
    for dim, raw_weight in active_weights.items():
        dim_findings = grouped.get(dim, [])
        score = _estimate_score(dim_findings, llm_scores.get(dim))
        dimensions.append(
            DimensionScore(
                dimension=dim,
                score=score,
                grade=score_to_grade(score),
                findings_count=len(dim_findings),
                weight=round(raw_weight / total, 3),
            )
        )
    return dimensions


def _group_findings_by_dimension(
    findings: tuple[Finding, ...],
) -> dict[Dimension, list[Finding]]:
    """Pre-group findings by dimension in a single pass (O(n)).

    Uses ``dict.setdefault`` for O(1) amortized insertion per finding.
    No secondary iteration or sorting required — findings are bucketed
    as they are encountered.
    """
    # O(n) single-pass grouping — one dict lookup per finding
    grouped: dict[Dimension, list[Finding]] = {}
    for f in findings:
        grouped.setdefault(f.dimension, []).append(f)
    return grouped


_PENALTY_MAP: dict[str, float] = {
    "critical": 15.0,
    "high": 8.0,
    "medium": 3.0,
    "low": 1.0,
    "info": 0.0,
}
_MAX_PENALTY: float = 55.0


def _has_insufficient_data(findings: list[Finding]) -> bool:
    """Detect if any finding admits insufficient code was provided."""
    for f in findings:
        text = f"{f.title} {f.description}".lower()
        if "insufficient" in text and ("code" in text or "content" in text):
            return True
    return False


def _estimate_score(
    findings: list[Finding],
    llm_score: float | None = None,
) -> float:
    """Compute dimension score from findings using the deterministic penalty formula.

    The score is a pure function of the finding set: severity-weighted
    confidence-scaled penalties subtracted from 100, capped at the
    ``_MAX_PENALTY`` floor. **The LLM holistic ``dimension_score`` is
    deliberately ignored** — see PR #60 / scoring investigation in
    ``docs/launch/reports/v0.6.0/SCORING-ANALYSIS.md`` for the data.

    Why we dropped the 40/60 LLM blend:

    - Three identical-code self-scans produced overall scores 92/85/85
      (8-pt spread) and security scores 99/93/77 (22-pt spread). The
      penalty-only score for security was 96/98/96 across the same
      runs — i.e. the LLM holistic was responsible for ~95% of the
      variance.
    - The LLM has no privileged information about "what severity should
      this dimension hold" beyond what its own findings already encode.
      Blending its overall guess with the formula adds noise without
      adding signal.
    - Penalty-only is the contract users want: *if the same set of
      findings arrives twice, you get the same score twice.* Variance
      now lives entirely upstream — in which findings the model
      surfaces — where it belongs and where users can attack it
      (averaging across runs, deduping semantically, etc.).

    Args:
        findings: Findings for a single dimension.
        llm_score: Ignored. Accepted for backward compatibility with
            callers that pass it; will be removed in a future major.

    Returns:
        Penalty-only dimension score between 0 and 100.
    """
    if not findings:
        return DEFAULT_DIMENSION_SCORE
    return round(_compute_penalty_score(findings), 1)


def _compute_penalty_score(findings: list[Finding]) -> float:
    """Confidence-weighted penalty calculation.

    Higher-confidence findings penalize more than uncertain ones.
    A confidence=0.98 critical counts fully; confidence=0.72 counts ~72%.
    """
    raw_penalty = sum(_PENALTY_MAP.get(f.severity, 0.0) * f.confidence for f in findings)
    capped = min(raw_penalty, _MAX_PENALTY)
    return max(0.0, 100.0 - capped)


# ── Role/dimension mapping ────────────────────────────────────

_ROLE_TO_DIM: dict[AgentRole, Dimension] = {
    "architecture": "architecture",
    "security": "security",
    "quality": "quality",
    "documentation": "documentation",
    "dependency": "maintainability",
    "performance": "performance",
}

_DIM_TO_ROLE: dict[Dimension, AgentRole] = {v: k for k, v in _ROLE_TO_DIM.items()}


def _role_to_dimension(role: AgentRole) -> Dimension:
    return _ROLE_TO_DIM.get(role, "architecture")


def _dimension_to_role(dim: Dimension) -> AgentRole:
    return _DIM_TO_ROLE.get(dim, "architecture")


# ── Observer helper ───────────────────────────────────────────


def _notify(
    observer: ProgressObserver | None,
    method: str,
    *args: object,
) -> None:
    """Call observer method if observer is present."""
    if observer is not None:
        getattr(observer, method)(*args)
