"""Value objects for cases, stored responses and results."""

from __future__ import annotations

from typing import Literal, get_args

from pydantic import BaseModel, Field, JsonValue

from spectra.entities.enums import AgentRole, Dimension, Severity
from spectra.entities.models import AnalysisReport, Finding

ROLES: tuple[AgentRole, ...] = get_args(AgentRole)

Variant = Literal["flawed", "fixed"]
"""``flawed`` contains the labelled defect; ``fixed`` is the same repo without it."""

VARIANTS: tuple[Variant, ...] = get_args(Variant)

SetKind = Literal["synthetic", "recorded"]
"""``synthetic`` responses were written by hand; ``recorded`` ones came from a model."""

LabelStatus = Literal["found", "lost", "missed"]
"""``lost`` means a specialist reported the defect but the final report does not."""


class EvalError(Exception):
    """The eval cannot produce a trustworthy result."""


class Label(BaseModel, frozen=True, extra="forbid"):
    """One known defect in the flawed variant.

    Attributes:
        file: Repo-relative path of the defect.
        line_start: First line of the defect in the flawed variant.
        line_end: Last line of the defect in the flawed variant.
        dimensions: Dimensions that may report it. The first one is the
            dimension whose score should drop.
        severities: Severities a reasonable reviewer could assign.
        keywords: At least one must appear in the finding's title or
            description, so an unrelated finding nearby earns no credit.
    """

    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    dimensions: tuple[Dimension, ...] = Field(min_length=1)
    severities: tuple[Severity, ...] = Field(min_length=1)
    keywords: tuple[str, ...] = Field(min_length=1)


class Case(BaseModel, frozen=True, extra="forbid"):
    """A labelled defect plus the flawed and fixed versions of its repo."""

    id: str
    description: str
    label: Label


class StoredResponse(BaseModel, frozen=True, extra="forbid"):
    """One agent response. ``recorded`` sets must carry the provenance fields."""

    response: JsonValue
    model: str = ""
    effort: str | None = None
    prompt_sha256: str = ""


class RecordingSet(BaseModel, frozen=True, extra="forbid"):
    """Contents of a set's ``set.json``."""

    kind: SetKind
    description: str


class PipelineRun(BaseModel, frozen=True):
    """A finished report plus what the specialists said before critique."""

    report: AnalysisReport
    specialist_findings: tuple[Finding, ...]
    failed_agents: tuple[AgentRole, ...]


class VariantRun(BaseModel, frozen=True):
    """What the scorer needs from one pipeline run."""

    found_by_specialists: bool
    in_report: bool
    severity: Severity | None
    unlabelled_findings: int
    dimension_score: float | None
    overall_score: float
    failed_agents: tuple[AgentRole, ...]


class CaseResult(BaseModel, frozen=True):
    """Outcome of one case across both variants."""

    case_id: str
    dimension: Dimension
    status: LabelStatus
    severity: Severity | None
    severity_ok: bool
    false_alarm: bool
    fixed_scores_higher: bool
    flawed: VariantRun
    fixed: VariantRun


class Summary(BaseModel, frozen=True):
    """Counts over all cases. Counts, not percentages: the case set is small."""

    cases: int
    found_by_specialists: int
    found: int
    severity_ok: int
    false_alarms: int
    fixed_scores_higher: int
    unlabelled_findings: int
    failed_agents: int


class EvalResult(BaseModel, frozen=True):
    """Full result of replaying one recording set."""

    set_name: str
    kind: SetKind
    models: tuple[str, ...]
    summary: Summary
    cases: tuple[CaseResult, ...]
