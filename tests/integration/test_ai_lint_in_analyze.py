"""``spectra analyze`` shows ai-lint findings without letting them touch the score.

The scan runs on a real directory; the LLM pipeline is replaced by a stub that
returns a finished report, so no API call is made.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from rich.console import Console

from spectra.adapters.analysis_presenter import present_scorecard
from spectra.adapters.json_report import build_json_payload
from spectra.adapters.pr_comment_renderer import render_pr_comment
from spectra.adapters.sarif_report import build_sarif
from spectra.entities.ai_lint import AgentScanFinding, AgentScanReport
from spectra.entities.models import (
    AnalysisReport,
    AnalysisRequest,
    Codebase,
    DimensionScore,
    Policy,
    ScoreCard,
    Waiver,
    compute_finding_signature,
)
from spectra.infrastructure import main
from spectra.infrastructure.report_adapter import ReportAdapter
from spectra.use_cases.analyze_repository import PipelineContext
from spectra.use_cases.policy_evaluation import evaluate_policy

_WORKFLOW = """on: pull_request_target
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      # spectra: ignore-next-line ai-workflow-privileged-trigger
      - uses: anthropics/claude-code-action@v1
        with:
          anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}
"""
_WORKFLOW_PATH = ".github/workflows/ai.yml"
_RULE = "ai-workflow-privileged-trigger"


def _report() -> AnalysisReport:
    dim = DimensionScore(dimension="security", score=100.0, grade="A+", findings_count=0, weight=1.0)
    card = ScoreCard(overall_score=100.0, overall_grade="A+", dimensions=(dim,), total_findings=0)
    return AnalysisReport(
        repo_url="https://github.com/test/repo",
        repo_name="repo",
        score_card=card,
        findings=(),
        analysis_duration_seconds=1.0,
        total_tokens_used=0,
        total_cost_usd=0.0,
        agents_used=("security",),
    )


def _finding(**overrides: object) -> AgentScanFinding:
    fields: dict[str, object] = {
        "rule_id": _RULE,
        "severity": "high",
        "title": "AI job on a privileged trigger",
        "file_path": _WORKFLOW_PATH,
        "line": 1,
        "evidence": "on: pull_request_target",
        "recommendation": "Use pull_request",
        "reference": "https://example.com",
    }
    return AgentScanFinding.model_validate({**fields, **overrides})


def _with_scan(*findings: AgentScanFinding, classification: str = "confidential") -> AnalysisReport:
    scan = AgentScanReport(findings=findings, files_scanned=3)
    return _report().model_copy(update={"ai_lint": scan, "classification": classification})


def _waiver(finding: AgentScanFinding) -> Waiver:
    return Waiver(
        repo_signature="0" * 32,
        finding_signature=compute_finding_signature(finding.file_path, finding.rule_id, finding.severity),
        reason="read-only triage bot",
        waived_by="alice",
        waived_at=datetime.now(UTC),
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / _WORKFLOW_PATH
    path.parent.mkdir(parents=True)
    path.write_text(_WORKFLOW, encoding="utf-8")
    return tmp_path


async def _run(repo: Path, monkeypatch: pytest.MonkeyPatch, waivers: tuple[Waiver, ...] = ()) -> AnalysisReport:
    async def fake_pipeline(_ctx: object) -> AnalysisReport:
        return _report()

    monkeypatch.setattr(main, "analyze_repository", fake_pipeline)
    monkeypatch.setattr(main, "_attach_receipt", lambda report, _run_id: report)
    url = "https://github.com/test/repo"
    ctx = PipelineContext(
        request=AnalysisRequest(repo_url=url),
        codebase=Codebase(repo_url=url, repo_name="repo", local_path=str(repo), file_tree=()),
        meta_prompter=AsyncMock(),
        specialists=[],
        waivers=waivers,
    )
    return await main._run_and_stamp(ctx, "confidential", "run-1")


async def test_analyze_reports_finding_without_changing_the_score(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = await _run(repo, monkeypatch)
    assert report.ai_lint is not None
    # The inline pragma in the workflow is ignored on purpose.
    assert [f.rule_id for f in report.ai_lint.findings] == [_RULE]
    assert report.score_card == _report().score_card
    assert report.findings == ()


async def test_secret_in_an_ignored_workflow_stays_out_of_the_report(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ai-lint reads files the pre-flight scan skips, so its evidence is redacted."""
    secret = "ghp_" + "a1B2" * 9
    prompt = f"          prompt: use {secret} on ${{{{ github.event.pull_request.title }}}}\n"
    (repo / _WORKFLOW_PATH).write_text(_WORKFLOW + prompt, encoding="utf-8")
    (repo / ".spectraignore").write_text(".github/\n", encoding="utf-8")
    report = await _run(repo, monkeypatch)
    assert report.ai_lint is not None
    assert any("use [redacted] on" in f.evidence for f in report.ai_lint.findings)
    written = Path(ReportAdapter().render(report, str(repo / "report.html")))
    assert "[redacted]" in written.read_text(encoding="utf-8")
    assert secret not in written.read_text(encoding="utf-8")
    assert secret not in report.model_dump_json()
    assert secret not in json.dumps(build_sarif(report))
    assert secret not in render_pr_comment(report)


async def test_signed_waiver_removes_finding_and_is_counted(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = await _run(repo, monkeypatch, (_waiver(_finding()),))
    assert report.ai_lint is not None
    assert report.ai_lint.findings == ()
    assert report.ai_lint.waived_count == 1


async def test_waiver_covers_only_the_exact_path_on_disk(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Both names are displayed as "a b.yml".
    workflows = repo / ".github/workflows"
    (repo / _WORKFLOW_PATH).rename(workflows / "a b.yml")
    (workflows / "a\tb.yml").write_text(_WORKFLOW, encoding="utf-8")
    for signed in (".github/workflows/a b.yml", ".github/workflows/a\tb.yml"):
        report = await _run(repo, monkeypatch, (_waiver(_finding(file_path=signed)),))
        assert report.ai_lint is not None
        assert (len(report.ai_lint.findings), report.ai_lint.waived_count) == (1, 1)


async def test_scanner_crash_keeps_the_analysis_and_warns(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_args: object) -> AgentScanReport:
        raise RuntimeError("boom")

    monkeypatch.setattr(main, "lint_repository", boom)
    report = await _run(repo, monkeypatch)
    assert report.ai_lint is None
    assert "ai-lint did not run" in caplog.text


def test_policy_gate_ignores_ai_lint_findings() -> None:
    policy = Policy(severity_gate="low", forbidden_rule_ids=(_RULE,))
    assert evaluate_policy(policy, _with_scan(_finding())) == ()


def test_sarif_marks_results_as_unscored_and_declares_rules() -> None:
    run = json.loads(json.dumps(build_sarif(_with_scan(_finding()))))["runs"][0]
    result = run["results"][0]
    assert result["ruleId"] == _RULE
    assert result["properties"]["scored"] is False
    assert "not scored" in result["message"]["text"]
    assert _RULE in {rule["id"] for rule in run["tool"]["driver"]["rules"]}


def test_public_reports_leave_ai_lint_out(tmp_path: Path) -> None:
    report = _with_scan(_finding(), classification="public")
    assert build_json_payload(report)["ai_lint"] is None
    run = json.loads(json.dumps(build_sarif(report)))["runs"][0]
    assert run["results"] == []
    assert run["tool"]["driver"]["rules"] == []
    written = ReportAdapter().render(report, str(tmp_path / "report.html"))
    assert _RULE not in Path(written).read_text(encoding="utf-8")


def test_html_section_is_labelled_and_escaped(tmp_path: Path) -> None:
    report = _with_scan(_finding(evidence="<script>alert(1)</script>"))
    written = ReportAdapter().render(report, str(tmp_path / "report.html"))
    html = Path(written).read_text(encoding="utf-8")
    assert "AI Workflow Checks (not scored)" in html
    assert _RULE in html
    assert "<script>alert(1)</script>" not in html


def test_html_has_no_section_when_scan_did_not_run(tmp_path: Path) -> None:
    written = ReportAdapter().render(_report(), str(tmp_path / "report.html"))
    assert "AI Workflow Checks" not in Path(written).read_text(encoding="utf-8")


def test_pr_comment_lists_finding_without_evidence() -> None:
    hostile = _finding(evidence="see https://evil.example", file_path=".github/workflows/a`@bob`.yml")
    body = render_pr_comment(_with_scan(hostile))
    assert "### AI workflow checks (1, not scored)" in body
    assert "No scored findings" in body
    assert "evil.example" not in body
    assert "a`" not in body


def test_pr_comment_rule_id_cannot_leave_its_code_span() -> None:
    body = render_pr_comment(_with_scan(_finding(rule_id="x`\n\n@bob")))
    assert "x`" not in body
    assert "\n@bob" not in body


def test_pr_comment_is_unchanged_when_ai_lint_is_clean() -> None:
    assert render_pr_comment(_with_scan()) == render_pr_comment(_report())


@pytest.mark.parametrize(
    ("findings", "expected"),
    [((_finding(),), "ai-lint: 1 high (not scored)"), ((), "ai-lint: no findings in 3 file(s) (not scored)")],
)
def test_terminal_prints_one_labelled_line(findings: tuple[AgentScanFinding, ...], expected: str) -> None:
    out = io.StringIO()
    present_scorecard(_with_scan(*findings), Console(file=out, width=100))
    assert expected in out.getvalue()
