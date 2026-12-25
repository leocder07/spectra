"""Match findings to labels and turn runs into counts."""

from __future__ import annotations

from evals.models import Case, CaseResult, Label, LabelStatus, PipelineRun, Summary, Variant, VariantRun
from spectra.entities.enums import coerce_severity
from spectra.entities.models import Finding

LINE_TOLERANCE = 3
"""Models often cite the enclosing block, so allow a few lines of drift."""


def matches(label: Label, finding: Finding, variant: Variant) -> bool:
    """True when ``finding`` describes the labelled defect.

    Line numbers only apply to the flawed variant. In the fixed variant the
    code has moved, and claiming the defect anywhere in the file is wrong.
    """
    text = f"{finding.title} {finding.description}".lower()
    return (
        finding.dimension in label.dimensions
        and _same_file(label.file, finding.location.file_path)
        and any(k.lower() in text for k in label.keywords)
        and (variant == "fixed" or _overlaps(label, finding))
    )


def score_variant(label: Label, variant: Variant, run: PipelineRun) -> VariantRun:
    """Reduce one pipeline run to the facts the metrics need."""
    reported = [f for f in run.report.findings if matches(label, f, variant)]
    primary = sorted(reported, key=lambda f: label.dimensions.index(f.dimension))
    scores = {d.dimension: d.score for d in run.report.score_card.dimensions}
    return VariantRun(
        found_by_specialists=any(matches(label, f, variant) for f in run.specialist_findings),
        in_report=bool(reported),
        severity=coerce_severity(primary[0].severity) if primary else None,
        unlabelled_findings=len(run.report.findings) - len(reported),
        dimension_score=scores.get(label.dimensions[0]),
        overall_score=run.report.score_card.overall_score,
        failed_agents=run.failed_agents,
    )


def score_case(case: Case, flawed: VariantRun, fixed: VariantRun) -> CaseResult:
    """Compare the two variants of one case."""
    return CaseResult(
        case_id=case.id,
        dimension=case.label.dimensions[0],
        status=_status(flawed),
        severity=flawed.severity,
        severity_ok=flawed.severity in case.label.severities,
        false_alarm=fixed.in_report,
        fixed_scores_higher=_scores_higher(fixed, flawed),
        flawed=flawed,
        fixed=fixed,
    )


def summarise(cases: tuple[CaseResult, ...]) -> Summary:
    """Count outcomes over all cases."""
    return Summary(
        cases=len(cases),
        found_by_specialists=sum(c.flawed.found_by_specialists for c in cases),
        found=sum(c.status == "found" for c in cases),
        severity_ok=sum(c.severity_ok for c in cases),
        false_alarms=sum(c.false_alarm for c in cases),
        fixed_scores_higher=sum(c.fixed_scores_higher for c in cases),
        unlabelled_findings=sum(c.flawed.unlabelled_findings + c.fixed.unlabelled_findings for c in cases),
        failed_agents=sum(len(c.flawed.failed_agents) + len(c.fixed.failed_agents) for c in cases),
    )


def _status(flawed: VariantRun) -> LabelStatus:
    if flawed.in_report:
        return "found"
    return "lost" if flawed.found_by_specialists else "missed"


def _scores_higher(fixed: VariantRun, flawed: VariantRun) -> bool:
    if fixed.dimension_score is None or flawed.dimension_score is None:
        return False
    return fixed.dimension_score > flawed.dimension_score


def _same_file(labelled: str, reported: str) -> bool:
    """Accept path suffixes, as the pipeline's own path check does."""
    return bool(reported) and (labelled == reported or labelled.endswith(f"/{reported}"))


def _overlaps(label: Label, finding: Finding) -> bool:
    start = finding.location.line_start
    end = finding.location.line_end or start
    return start <= label.line_end + LINE_TOLERANCE and end >= label.line_start - LINE_TOLERANCE
