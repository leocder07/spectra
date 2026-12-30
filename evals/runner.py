"""Run eval repos through the real agents and pipeline."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from evals.gateways import CapturingGateway, EvalGateway, ReplayGateway
from evals.models import ROLES, VARIANTS, Case, EvalError, EvalResult, PipelineRun, Variant, VariantRun
from evals.scoring import score_case, score_variant, summarise
from evals.store import Responses, Store
from spectra.entities.enums import AgentRole
from spectra.entities.errors import AgentError
from spectra.entities.models import AgentOutput, AnalysisRequest, Codebase
from spectra.infrastructure.agents.agent_factory import AgentFactory
from spectra.infrastructure.agents.base_agent import BaseAgent
from spectra.use_cases.analyze_repository import PipelineContext, analyze_repository
from spectra.use_cases.interfaces import LLMGateway

if TYPE_CHECKING:
    from collections.abc import Mapping

_SPECIALISTS: tuple[AgentRole, ...] = tuple(r for r in ROLES if r not in ("meta_prompter", "critique"))


@dataclass
class _ObservedAgent:
    """Keep an agent's output; the report alone hides what critique removed."""

    agent: BaseAgent
    output: AgentOutput | None = field(default=None)
    started: bool = False

    @property
    def role(self) -> AgentRole:
        return self.agent.role

    async def run(self, user_prompt: str) -> AgentOutput:
        self.started = True
        self.output = await self.agent.run(user_prompt)
        return self.output


async def run_pipeline(files: dict[str, str], gateways: Mapping[AgentRole, EvalGateway]) -> PipelineRun:
    """Analyze ``files`` with no cache, git or network adapter wired."""
    agents = {role: _ObservedAgent(AgentFactory(gateway=gateways[role]).create(role)) for role in ROLES}
    ctx = PipelineContext(
        request=AnalysisRequest(repo_url="eval://case"),
        codebase=Codebase(repo_url="eval://case", repo_name="case", local_path="", file_tree=tuple(files)),
        meta_prompter=agents["meta_prompter"],
        specialists=[agents[r] for r in _SPECIALISTS],
        critique_agent=agents["critique"],
        source_files=files,
    )
    try:
        report = await analyze_repository(ctx)
    finally:
        # A stale recording fails every specialist: name it, not the SPEC-007 it causes.
        _raise_gateway_problems(gateways)
    outputs = {role: a.output for role, a in agents.items()}
    findings = tuple(f for r in _SPECIALISTS if (out := outputs[r]) is not None for f in out.findings)
    # The pipeline skips critique after two specialist failures; that is not a failure.
    failed = tuple(r for r in ROLES if agents[r].started and outputs[r] is None)
    return PipelineRun(report=report, specialist_findings=findings, failed_agents=failed)


def _raise_gateway_problems(gateways: Mapping[AgentRole, EvalGateway]) -> None:
    problems = [f"{role}: {g.problem}" for role, g in gateways.items() if g.problem]
    if problems:
        raise EvalError("; ".join(problems))


def evaluate(store: Store, set_name: str) -> EvalResult:
    """Replay a recording set over every case."""
    # An explicit factory leaves the caller's current event loop alone.
    return asyncio.run(_evaluate(store, set_name), loop_factory=asyncio.new_event_loop)


async def _evaluate(store: Store, set_name: str) -> EvalResult:
    kind = store.recording_set(set_name).kind
    results = []
    models: set[str] = set()
    for case in store.cases():
        runs: dict[Variant, VariantRun] = {}
        for variant in VARIANTS:
            responses = store.responses(set_name, case, variant)
            models |= {r.model for r in responses.values() if r.model}
            gateways = {role: ReplayGateway(r, kind) for role, r in responses.items()}
            runs[variant] = await _run_variant(store, (case, variant), gateways)
        results.append(score_case(case, runs["flawed"], runs["fixed"]))
    cases = tuple(results)
    return EvalResult(set_name=set_name, kind=kind, models=tuple(sorted(models)), summary=summarise(cases), cases=cases)


async def _run_variant(
    store: Store, target: tuple[Case, Variant], gateways: Mapping[AgentRole, EvalGateway]
) -> VariantRun:
    case, variant = target
    try:
        run = await run_pipeline(store.files(case, variant), gateways)
    except (EvalError, AgentError, ValueError) as exc:  # an unusable plan aborts the whole scan
        raise EvalError(f"{case.id}/{variant}: {exc}") from exc
    return score_variant(case.label, variant, run)


async def capture_responses(files: dict[str, str], inner: LLMGateway) -> Responses:
    """Run the pipeline against ``inner`` and return the responses to store."""
    gateways = {role: CapturingGateway(inner) for role in ROLES}
    await run_pipeline(files, gateways)
    captured = {role: g.captured for role, g in gateways.items()}
    missing = [role for role, c in captured.items() if c is None]
    if missing:
        raise EvalError(f"no response captured for {', '.join(missing)}")
    return {role: c for role, c in captured.items() if c is not None}
