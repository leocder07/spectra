"""Model output and file names must not steer the terminal, SARIF or PR comment."""

from __future__ import annotations

from io import StringIO

import pytest
from rich.console import Console

from spectra.adapters.pr_comment_renderer import render_pr_comment
from spectra.adapters.progress_reporter import SPECTRA_THEME, RichProgressReporter
from spectra.adapters.sarif_report import build_sarif
from spectra.entities.models import AnalysisReport, DimensionScore, FileLocation, Finding, ScoreCard

_UNMATCHED_MARKUP = "src/[/bold]x.py"
_RIGHT_TO_LEFT = chr(0x202E)


def _finding(finding_id: str, *, rule_id: str = "", path: str = "a.py") -> Finding:
    return Finding(
        id=finding_id,
        dimension="security",
        severity="high",
        title="t",
        description="d",
        location=FileLocation(file_path=path, line_start=1),
        recommendation="r",
        agent_role="security",
        confidence=0.9,
        rule_id=rule_id,
    )


def _report(findings: tuple[Finding, ...], total: int | None = None) -> AnalysisReport:
    count = len(findings) if total is None else total
    dim = DimensionScore(dimension="security", score=85.0, grade="B", findings_count=count, weight=1.0)
    return AnalysisReport(
        repo_url="https://example.com/r",
        repo_name="r",
        score_card=ScoreCard(overall_score=85.0, overall_grade="B", dimensions=(dim,), total_findings=count),
        findings=findings,
        analysis_duration_seconds=1.0,
        total_tokens_used=1,
        total_cost_usd=0.1,
        agents_used=("security",),
    )


@pytest.mark.parametrize("method", ["on_stage_start", "on_stage_complete", "on_error"])
def test_markup_in_a_message_is_printed_not_obeyed(method: str) -> None:
    out = StringIO()
    reporter = RichProgressReporter(console=Console(file=out, theme=SPECTRA_THEME, width=200))

    getattr(reporter, method)("ANALYZE", f"{_UNMATCHED_MARKUP} \x1b[2J")

    assert _UNMATCHED_MARKUP in out.getvalue()
    assert "\x1b" not in out.getvalue()


def test_markup_in_an_agent_error_is_printed_not_obeyed() -> None:
    out = StringIO()
    reporter = RichProgressReporter(console=Console(file=out, theme=SPECTRA_THEME, width=200))
    reporter.on_agent_start("security")

    reporter.on_agent_failure("security", _UNMATCHED_MARKUP)
    reporter.stop()

    assert _UNMATCHED_MARKUP in out.getvalue()


def test_sarif_results_share_the_rule_a_specialist_named() -> None:
    findings = (_finding("sec-001", rule_id="sql-injection"), _finding("sec-002", rule_id="sql-injection"))

    run = build_sarif(_report((*findings, _finding("sec-003"))))["runs"][0]

    ids = [r["ruleId"] for r in run["results"]]
    assert ids == ["spectra/security/sql-injection"] * 2 + ["spectra/security/sec-003"]
    assert [r["id"] for r in run["tool"]["driver"]["rules"]] == list(dict.fromkeys(ids))


def test_public_report_comment_says_findings_were_left_out() -> None:
    out = render_pr_comment(_report((), total=7))

    assert "7 findings are left out" in out
    assert "No findings" not in out


def test_invisible_characters_in_a_path_are_spelled_out() -> None:
    out = render_pr_comment(_report((_finding("sec-001", path=f"src/{_RIGHT_TO_LEFT}gpj.exe"),)))

    assert _RIGHT_TO_LEFT not in out
    assert "<U+202E>" in out
