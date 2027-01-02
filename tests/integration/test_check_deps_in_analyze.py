"""``analyze --check-deps``: opt-in, unscored, audited, and labelled in every output.

The LLM pipeline and OSV are both stubbed; nothing leaves the process.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from rich.console import Console

from spectra.adapters.analysis_presenter import present_scorecard
from spectra.adapters.analyze_options import AnalyzeOptions
from spectra.adapters.pr_comment_renderer import render_pr_comment
from spectra.adapters.sarif_report import build_sarif
from spectra.entities.audit import AuditEvent, Identity
from spectra.entities.dependency_audit import (
    Advisory,
    DependencyAuditReport,
    DependencyFinding,
    PackageRef,
    UncheckedDependency,
)
from spectra.entities.models import AnalysisReport, DimensionScore, Policy, ScoreCard
from spectra.entities.receipt import compute_report_hash
from spectra.infrastructure import main
from spectra.infrastructure.osv_adapter import OsvAdapter
from spectra.infrastructure.receipt_signer import InMemoryKeyStore
from spectra.infrastructure.report_adapter import ReportAdapter
from spectra.use_cases.policy_evaluation import evaluate_policy


def _report(audit: DependencyAuditReport | None = None, classification: str = "confidential") -> AnalysisReport:
    dim = DimensionScore(dimension="security", score=100.0, grade="A+", findings_count=0, weight=1.0)
    report = AnalysisReport(
        repo_url="https://github.com/test/repo",
        repo_name="repo",
        score_card=ScoreCard(overall_score=100.0, overall_grade="A+", dimensions=(dim,), total_findings=0),
        findings=(),
        analysis_duration_seconds=1.0,
        total_tokens_used=0,
        total_cost_usd=0.0,
        agents_used=("security",),
    )
    return report.model_copy(update={"dependency_audit": audit, "classification": classification})


def _audit(**overrides: object) -> DependencyAuditReport:
    finding = DependencyFinding(
        package=PackageRef(ecosystem="npm", name="@s/lodash", version="4.17.15", file_path="a`@bob`/package-lock.json"),
        advisory=Advisory(
            id="GHSA-1", summary="<script>alert(1)</script>", severity="high", fixed_versions=("4.17.21",)
        ),
    )
    fields: dict[str, object] = {
        "status": "partial",
        "feed": "api.osv.dev",
        "findings": (finding,),
        "packages_checked": 7,
        "unchecked": (UncheckedDependency(name="acme-core", file_path="uv.lock", reason="excluded"),),
        "files_read": ("a/package-lock.json",),
    }
    return DependencyAuditReport.model_validate({**fields, **overrides})


def _context(repo: Path, events: list[AuditEvent]) -> SimpleNamespace:
    async def emit(event: AuditEvent) -> None:
        events.append(event)

    return SimpleNamespace(
        codebase=SimpleNamespace(local_path=str(repo), file_tree=("requirements.txt",)),
        audit_port=SimpleNamespace(emit=emit),
        actor=Identity(actor="alice", source="env", confidence="medium"),
        cache_port=None,
        run_id="run-1",
        spectra_version="0",
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "requirements.txt").write_text("jinja2==2.4.1\nacme-core==1.0\n", encoding="utf-8")
    return tmp_path


async def test_lookup_is_audited_before_anything_is_sent(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[AuditEvent] = []
    events_at_request: list[int] = []

    def osv(request: httpx.Request) -> httpx.Response:
        events_at_request.append(len(events))
        assert b"acme" not in request.content
        return httpx.Response(200, json={"results": [{}]})

    monkeypatch.setattr(main, "OsvAdapter", lambda: OsvAdapter(transport=httpx.MockTransport(osv)))
    audit = await main._check_dependencies(_context(repo, events), ("acme-*",))  # type: ignore[arg-type]
    assert audit is not None
    assert (audit.packages_checked, audit.findings) == (1, ())
    assert events_at_request == [1]
    assert events[0].event == "egress.advisory_lookup"
    assert events[0].payload == {"host": "api.osv.dev", "packages": 1, "not_sent": 1}


async def test_a_bug_in_the_check_never_costs_the_analysis(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(main, "build_inventory", MagicMock(side_effect=RuntimeError("boom")))
    assert await main._check_dependencies(_context(repo, []), ()) is None  # type: ignore[arg-type]
    assert "dependency check did not run" in caplog.text


@pytest.mark.parametrize("enabled", [False, True])
async def test_run_analysis_only_checks_when_asked(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, enabled: bool
) -> None:
    check = AsyncMock(return_value=_audit())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(main, "_check_dependencies", check)
    monkeypatch.setattr(main, "_run_and_stamp", AsyncMock(return_value=_report()))
    monkeypatch.setattr(main, "_ingest_workspace", AsyncMock(return_value=(str(repo), ["requirements.txt"], {})))
    output = tmp_path / "out.json"
    report = await main._run_analysis(
        AnalyzeOptions(str(repo), str(output), output_format="json", no_cache=True, no_memory=True, check_deps=enabled)
    )
    assert check.await_count == int(enabled)
    assert report.score_card == _report().score_card
    assert (json.loads(output.read_text())["dependency_audit"] is not None) is enabled


@pytest.mark.parametrize("classification", ["confidential", "public"])
async def test_receipt_covers_the_dependency_section(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, classification: str
) -> None:
    keystore = InMemoryKeyStore(tmp_path / "key.pub")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(main, "KeyringReceiptKeyStore", lambda **_: keystore)
    monkeypatch.setattr(main, "_check_dependencies", AsyncMock(return_value=_audit()))
    monkeypatch.setattr(main, "_run_and_stamp", AsyncMock(return_value=_report(classification=classification)))
    monkeypatch.setattr(main, "_ingest_workspace", AsyncMock(return_value=(str(repo), ["requirements.txt"], {})))
    output = tmp_path / "out.json"
    await main._run_analysis(
        AnalyzeOptions(str(repo), str(output), output_format="json", no_cache=True, no_memory=True, check_deps=True)
    )
    written = json.loads(output.read_text())
    assert compute_report_hash(written) == written["receipt"]["report_hash"]


def test_policy_gate_ignores_dependency_findings() -> None:
    assert evaluate_policy(Policy(severity_gate="low"), _report(_audit())) == ()


def test_sarif_declares_the_rule_of_each_dependency_result() -> None:
    (run,) = build_sarif(_report(_audit()))["runs"]  # type: ignore[misc]
    declared = [rule["id"] for rule in run["tool"]["driver"]["rules"]]
    assert [r["ruleId"] for r in run["results"]] == [i for i in declared if "vulnerable-dependency" in i]


def test_sarif_marks_results_as_unscored() -> None:
    (result,) = build_sarif(_report(_audit()))["runs"][0]["results"]  # type: ignore[index]
    assert result["ruleId"] == "spectra/vulnerable-dependency/GHSA-1"
    assert result["properties"]["scored"] is False
    assert "Fixed in 4.17.21" in result["message"]["text"]


def test_public_reports_leave_the_section_out(tmp_path: Path) -> None:
    report = _report(_audit(), classification="public")
    assert main.build_json_payload(report)["dependency_audit"] is None
    assert build_sarif(report)["runs"][0]["results"] == []  # type: ignore[index]
    written = ReportAdapter().render(report, str(tmp_path / "report.html"))
    assert "GHSA-1" not in Path(written).read_text(encoding="utf-8")


def test_html_section_is_labelled_escaped_and_lists_gaps(tmp_path: Path) -> None:
    written = ReportAdapter().render(_report(_audit()), str(tmp_path / "report.html"))
    html = Path(written).read_text(encoding="utf-8")
    assert "Vulnerable Dependencies (not scored)" in html
    assert "<script>alert(1)</script>" not in html
    assert "acme-core (excluded)" in html
    assert "7 package version(s) checked, 1 not checked" in html


def test_html_has_no_section_without_the_flag(tmp_path: Path) -> None:
    written = ReportAdapter().render(_report(), str(tmp_path / "report.html"))
    assert "Vulnerable Dependencies" not in Path(written).read_text(encoding="utf-8")


def test_pr_comment_lists_package_and_fix_without_advisory_text() -> None:
    body = render_pr_comment(_report(_audit()))
    assert "### Vulnerable dependencies (1, not scored)" in body
    assert "No scored findings" in body
    assert "fixed in `4.17.21`" in body
    assert "alert(1)" not in body
    assert "a`@bob`" not in body


def test_pr_comment_is_unchanged_without_findings() -> None:
    assert render_pr_comment(_report(_audit(findings=()))) == render_pr_comment(_report())


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, "⚠ deps: 1 high; 7 package version(s) checked, 1 not checked (not scored)"),
        ({"findings": ()}, "⚠ deps: no known vulnerabilities found; 7 package version(s) checked, 1 not checked"),
        ({"findings": (), "status": "complete", "unchecked": ()}, "✓ deps: no known vulnerabilities found"),
        ({"findings": (), "status": "failed", "error_code": "SPEC-015"}, "SPEC-015 advisory feed unreachable"),
        ({"findings": (), "status": "complete", "packages_checked": 0, "unchecked": (), "files_read": ()}, "⚠ deps:"),
    ],
)
def test_terminal_never_shows_a_check_mark_for_gaps(overrides: dict[str, object], expected: str) -> None:
    out = io.StringIO()
    present_scorecard(_report(_audit(**overrides)), Console(file=out, width=120))
    assert expected in out.getvalue()
