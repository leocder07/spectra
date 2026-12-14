"""CLI tests for --provider (OpenAI provider next to Anthropic)."""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from spectra.adapters.cli_controller import app, set_analyzer_factory
from spectra.entities.models import DimensionScore, ScoreCard, score_to_grade

runner = CliRunner()
_REPO = "https://github.com/test/repo"


def _plain(text: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).split())


def _fake_report() -> object:
    dims = tuple(
        DimensionScore(dimension=d, score=80.0, grade="B", findings_count=0, weight=w)
        for d, w in (
            ("architecture", 0.25),
            ("security", 0.25),
            ("quality", 0.20),
            ("documentation", 0.10),
            ("maintainability", 0.10),
            ("performance", 0.10),
        )
    )
    card = ScoreCard(overall_score=80.0, overall_grade=score_to_grade(80.0), dimensions=dims, total_findings=0)
    return SimpleNamespace(
        score_card=card,
        repo_name="repo",
        findings=(),
        total_findings=0,
        analysis_duration_seconds=1.0,
        total_cost_usd=0.0,
        is_degraded=False,
        degraded_dimensions=(),
    )


@pytest.fixture
def factory() -> AsyncMock:
    mock = AsyncMock(return_value=_fake_report())
    set_analyzer_factory(mock)
    return mock


class TestProviderFlag:
    def test_default_run_does_not_add_provider_key(self, factory: AsyncMock, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.delenv("SPECTRA_PROVIDER", raising=False)
        result = runner.invoke(app, ["analyze", _REPO])
        assert result.exit_code == 0
        assert "provider" not in factory.call_args.kwargs["agent_overrides"]

    def test_openai_provider_passed_in_overrides(self, factory: AsyncMock) -> None:
        result = runner.invoke(app, ["analyze", _REPO, "--provider", "openai"])
        assert result.exit_code == 0, result.output
        assert factory.call_args.kwargs["agent_overrides"]["provider"] == "openai"

    def test_env_var_selects_provider(self, factory: AsyncMock, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.setenv("SPECTRA_PROVIDER", "openai")
        result = runner.invoke(app, ["analyze", _REPO])
        assert result.exit_code == 0, result.output
        assert factory.call_args.kwargs["agent_overrides"]["provider"] == "openai"

    def test_banner_names_openai_and_drops_opus_pipeline_box(self, factory: AsyncMock) -> None:
        result = runner.invoke(app, ["analyze", _REPO, "--provider", "openai"])
        out = _plain(result.output)
        assert "llm: openai" in out
        assert "opus-4.7" not in out

    def test_unknown_provider_rejected_before_analyzer_runs(self, factory: AsyncMock) -> None:
        result = runner.invoke(app, ["analyze", _REPO, "--provider", "gemini"])
        assert result.exit_code == 1
        assert "Invalid provider" in _plain(result.output)
        factory.assert_not_called()

    def test_claude_model_on_openai_provider_rejected(self, factory: AsyncMock) -> None:
        result = runner.invoke(app, ["analyze", _REPO, "--provider", "openai", "--model", "claude-opus-4-7"])
        assert result.exit_code == 1
        assert "not served by provider 'openai'" in _plain(result.output)
        factory.assert_not_called()

    def test_openai_model_on_default_provider_rejected(self, factory: AsyncMock, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        monkeypatch.delenv("SPECTRA_PROVIDER", raising=False)
        result = runner.invoke(app, ["analyze", _REPO, "--model", "gpt-6.3-astra"])
        assert result.exit_code == 1
        assert "Set --provider to match the model" in _plain(result.output)
        factory.assert_not_called()

    def test_openai_per_role_effort_override_accepted(self, factory: AsyncMock) -> None:
        result = runner.invoke(app, ["analyze", _REPO, "--provider", "openai", "--security-effort", "max"])
        assert result.exit_code == 0, result.output
        overrides = factory.call_args.kwargs["agent_overrides"]
        assert overrides["efforts"] == {"security": "max"}
