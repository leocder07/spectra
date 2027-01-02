"""The record of what a report was made from."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from spectra import __version__
from spectra.adapters.json_report import build_json_payload
from spectra.entities.models import AnalysisReport, AnalysisRequest, Codebase, ScoreCard
from spectra.entities.receipt import compute_report_hash
from spectra.entities.scan_record import CommitState
from spectra.infrastructure import git_commit, main
from spectra.infrastructure.git_adapter import GitAdapter
from spectra.infrastructure.scan_record import attach_scan_record
from spectra.use_cases.analyze_repository import PipelineContext
from spectra.use_cases.resolve_agent_configs import resolve_agent_configs

if TYPE_CHECKING:
    from pathlib import Path

    from spectra.entities.enums import ValidationStatus

_STATE = CommitState(commit="a" * 40, files_match_commit=True)


def _report(status: ValidationStatus = "validated") -> AnalysisReport:
    return AnalysisReport(
        repo_url="https://example.com/r",
        repo_name="r",
        score_card=ScoreCard(overall_score=90.0, overall_grade="A", dimensions=(), total_findings=0),
        findings=(),
        analysis_duration_seconds=1.0,
        total_tokens_used=0,
        total_cost_usd=0.0,
        agents_used=("security",),
        validation_status=status,
    )


def test_record_names_the_commit_and_the_settings_used() -> None:
    configs = resolve_agent_configs({"models": {"security": "claude-sonnet-4-6"}, "efforts": {"security": "low"}})
    record = attach_scan_record(_report(), _STATE, configs).scan_record
    assert record is not None
    assert (record.commit, record.files_match_commit, record.spectra_version) == ("a" * 40, True, __version__)
    security = next(a for a in record.agents if a.role == "security")
    assert (security.model, security.effort) == ("claude-sonnet-4-6", "low")
    assert len({a.prompt_hash for a in record.agents}) == len(record.agents)


@pytest.mark.parametrize(
    ("status", "roles"),
    [
        ("validated", ["meta_prompter", "security", "critique"]),
        ("non-validated:quick-mode", ["meta_prompter", "security"]),
        ("non-validated:critique-skipped", ["meta_prompter", "security"]),
    ],
)
def test_only_agents_that_contributed_are_named(status: ValidationStatus, roles: list[str]) -> None:
    record = attach_scan_record(_report(status), _STATE, resolve_agent_configs({})).scan_record
    assert record is not None
    assert [a.role for a in record.agents] == roles


def test_changing_the_commit_changes_the_signed_hash() -> None:
    first, second = (
        attach_scan_record(_report(), CommitState(commit=c * 40), resolve_agent_configs({})) for c in ("a", "b")
    )
    assert compute_report_hash(build_json_payload(first)) != compute_report_hash(build_json_payload(second))


async def test_analyze_signs_the_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    signed: list[AnalysisReport] = []
    monkeypatch.setattr(main, "analyze_repository", AsyncMock(return_value=_report()))
    monkeypatch.setattr(main, "read_commit_state", lambda _codebase: _STATE)
    monkeypatch.setattr(main, "_attach_receipt", lambda report, _run_id: signed.append(report) or report)
    url = "https://example.com/r"
    ctx = PipelineContext(
        request=AnalysisRequest(repo_url=url),
        codebase=Codebase(repo_url=url, repo_name="r", local_path=str(tmp_path), file_tree=()),
        meta_prompter=AsyncMock(),
        specialists=[],
        agent_configs=resolve_agent_configs({}),
    )
    await main._run_and_stamp(ctx, "confidential", "run-1")
    assert signed[0].scan_record is not None
    assert signed[0].scan_record.commit == "a" * 40


async def test_edit_during_the_scan_is_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.py").write_text("edited = True\n", encoding="utf-8")
    git = GitAdapter()

    async def scan(_ctx: PipelineContext) -> AnalysisReport:
        await git.read_file(str(tmp_path), "a.py")
        return _report()

    monkeypatch.setattr(main, "analyze_repository", scan)
    monkeypatch.setattr(main, "read_commit_state", lambda _codebase: _STATE)
    monkeypatch.setattr(git_commit, "_committed_files", lambda _root, _commit: ({"a.py": "b" * 40}, False))
    monkeypatch.setattr(main, "_attach_receipt", lambda report, _run_id: report)
    ctx = PipelineContext(
        request=AnalysisRequest(repo_url="r"),
        codebase=Codebase(repo_url="r", repo_name="r", local_path=str(tmp_path), file_tree=("a.py",)),
        meta_prompter=AsyncMock(),
        specialists=[],
        git_port=git,
    )
    record = (await main._run_and_stamp(ctx, "confidential", "run-1")).scan_record
    assert record is not None
    assert record.files_match_commit is False
