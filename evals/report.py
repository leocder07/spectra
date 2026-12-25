"""Render results as text."""

from __future__ import annotations

from evals.models import CaseResult, EvalError, EvalResult, Summary

SYNTHETIC_NOTICE = (
    "SYNTHETIC: these responses were written by hand. The numbers check the\n"
    "harness and Spectra's own scoring code. They say nothing about any model."
)


def render(result: EvalResult) -> str:
    """Describe one result."""
    lines = [*_header(result), "", f"{'case':<20}{'status':<9}{'severity':<15}{'false alarm':<13}score: flawed, fixed"]
    lines += [_case_line(c) for c in result.cases]
    lines += ["", *(f"{name:<34}{value}" for name, value in _rows(result.summary))]
    return "\n".join(lines)


def render_comparison(before: EvalResult, after: EvalResult) -> str:
    """Put two results side by side. Refuses pairs that are not comparable."""
    if before.kind != after.kind:
        raise EvalError(f"cannot compare a {before.kind} set with a {after.kind} set")
    lines = [*_header(before), *_header(after), "", f"{'':<34}{before.set_name:<20}{after.set_name}"]
    pairs = zip(_rows(before.summary), _rows(after.summary), strict=True)
    lines += [f"{name:<34}{old:<20}{new}" for (name, old), (_, new) in pairs]
    lines += ["", *_changed_cases(before, after)]
    return "\n".join(lines)


def _header(result: EvalResult) -> list[str]:
    title = f"set {result.set_name} ({result.kind}) {', '.join(result.models)}".rstrip()
    return [title, SYNTHETIC_NOTICE] if result.kind == "synthetic" else [title]


def _rows(s: Summary) -> list[tuple[str, str]]:
    return [
        ("defects found by specialists", f"{s.found_by_specialists}/{s.cases}"),
        ("defects in the final report", f"{s.found}/{s.cases}"),
        ("severity acceptable", f"{s.severity_ok}/{s.found}"),
        ("false alarms on fixed code", f"{s.false_alarms}/{s.cases}"),
        ("fixed code scores higher", f"{s.fixed_scores_higher}/{s.cases}"),
        ("findings without a label", str(s.unlabelled_findings)),
        ("agent failures", str(s.failed_agents)),
    ]


def _case_line(c: CaseResult) -> str:
    severity = "-" if c.severity is None else f"{c.severity}{'' if c.severity_ok else ' (off)'}"
    order = "ok" if c.fixed_scores_higher else "not higher"
    scores = f"{_score(c.flawed.dimension_score)}, {_score(c.fixed.dimension_score)} {order}"
    return f"{c.case_id:<20}{c.status:<9}{severity:<15}{'yes' if c.false_alarm else 'no':<13}{scores}"


def _score(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def _changed_cases(before: EvalResult, after: EvalResult) -> list[str]:
    old = {c.case_id: _facts(c) for c in before.cases}
    lines = []
    for case in after.cases:
        changes = [
            f"  {name}: {was} -> {now}"
            for (name, was), (_, now) in zip(old[case.case_id], _facts(case), strict=True)
            if was != now
        ]
        lines += [case.case_id, *changes] if changes else []
    return lines or ["no case changed"]


def _facts(c: CaseResult) -> list[tuple[str, str]]:
    """Flatten every result field, so a comparison can't hide a change."""
    facts = [(k, str(v)) for k, v in c.model_dump(exclude={"case_id", "flawed", "fixed"}).items()]
    for name, run in (("flawed", c.flawed), ("fixed", c.fixed)):
        values = run.model_dump(mode="json").items()
        facts += [(f"{name}.{k}", ", ".join(v) or "none" if isinstance(v, list) else str(v)) for k, v in values]
    return facts
