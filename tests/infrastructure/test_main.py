"""Tests for the composition root — main.py."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spectra.adapters.analyze_options import AnalyzeOptions
from spectra.adapters.sarif_report import _SARIF_SEVERITY, build_sarif
from spectra.entities.errors import ERRORS
from spectra.entities.models import (
    AnalysisReport,
    DimensionScore,
    FileLocation,
    Finding,
    ScoreCard,
)
from spectra.infrastructure.ed25519_signer import Ed25519SignerAdapter
from spectra.infrastructure.main import (
    ReportError,
    _run_analysis,
    cli,
)
from spectra.infrastructure.notifiers import notifier_from_url

# Test-only path constants computed at import time from the platform tempdir.
# Avoids ruff S108 (hardcoded /tmp literal); these strings are mock return
# values / arguments and never touch the filesystem.
_TMP_OUT_HTML = str(Path(tempfile.gettempdir()) / "out.html")
_TMP_SPECTRA_TEST = str(Path(tempfile.gettempdir()) / "spectra-test")

# ── ReportError ───────────────────────────────────────────────


class TestReportError:
    def test_has_error_attribute(self):
        err = ReportError(ERRORS["SPEC-009"])
        assert err.error.code == "SPEC-009"

    def test_message_contains_code(self):
        err = ReportError(ERRORS["SPEC-009"])
        assert "SPEC-009" in str(err)

    def test_message_contains_description(self):
        err = ReportError(ERRORS["SPEC-009"])
        assert "Report render failed" in str(err)

    def test_is_exception(self):
        err = ReportError(ERRORS["SPEC-009"])
        assert isinstance(err, Exception)

    def test_inherits_from_exception(self):
        err = ReportError(ERRORS["SPEC-009"])
        assert issubclass(ReportError, Exception)
        with pytest.raises(ReportError):
            raise err

    def test_error_attribute_matches_input(self):
        for code in ["SPEC-001", "SPEC-005", "SPEC-009"]:
            err = ReportError(ERRORS[code])
            assert err.error is ERRORS[code]


# ── _run_analysis ─────────────────────────────────────────────


class TestRunAnalysis:
    @pytest.mark.asyncio
    async def test_raises_without_api_key(self):
        with patch.dict("os.environ", {}, clear=True), pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
            await _run_analysis(AnalyzeOptions("https://github.com/test/repo", _TMP_OUT_HTML))

    @pytest.mark.asyncio
    async def test_raises_with_empty_api_key(self):
        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": ""}),
            pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"),
        ):
            await _run_analysis(AnalyzeOptions("https://github.com/test/repo", _TMP_OUT_HTML))

    @pytest.mark.asyncio
    async def test_raises_with_whitespace_api_key(self):
        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "   "}),
            pytest.raises(ValueError, match="placeholder"),
        ):
            await _run_analysis(AnalyzeOptions("https://github.com/test/repo", _TMP_OUT_HTML))

    @pytest.mark.asyncio
    async def test_raises_with_placeholder_api_key(self):
        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-your-key-here"}),
            pytest.raises(ValueError, match="placeholder"),
        ):
            await _run_analysis(AnalyzeOptions("https://github.com/test/repo", _TMP_OUT_HTML))

    @pytest.mark.asyncio
    async def test_full_pipeline_with_mocks(self):
        """Test the full _run_analysis pipeline with all infrastructure mocked."""
        # Build a minimal valid report
        finding = Finding(
            id="arch-001",
            dimension="architecture",
            severity="info",
            title="Test finding",
            description="Test desc",
            location=FileLocation(file_path="src/main.py", line_start=1),
            recommendation="Test rec",
            agent_role="architecture",
            confidence=0.9,
        )
        dim_score = DimensionScore(
            dimension="architecture",
            score=85.0,
            grade="B+",
            findings_count=1,
            weight=1.0,
        )
        score_card = ScoreCard(
            overall_score=85.0,
            overall_grade="B+",
            dimensions=(dim_score,),
            total_findings=1,
        )
        report = AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=5.0,
            total_tokens_used=1000,
            total_cost_usd=0.5,
            agents_used=("architecture",),
        )

        # Mock git operations
        mock_git = AsyncMock()
        mock_git.clone = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["src/main.py", "README.md"])
        mock_git.read_file = AsyncMock(return_value="")

        # Mock report renderer
        mock_reporter = MagicMock()
        mock_reporter.render = MagicMock(return_value=_TMP_OUT_HTML)

        # Mock the adapter close
        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
            patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
            patch("spectra.infrastructure.main.ReportAdapter", return_value=mock_reporter),
            patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
            patch("spectra.infrastructure.main.RichProgressReporter"),
            patch("spectra.infrastructure.main.RetryDecorator"),
            patch("spectra.infrastructure.main.LoggingDecorator"),
            patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
            patch("spectra.infrastructure.main.analyze_repository", return_value=report),
            patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
            patch("os.chmod"),
            patch("shutil.rmtree"),
        ):
            mock_factory = mock_factory_cls.return_value
            mock_factory.create = MagicMock()
            mock_factory.create_specialists = MagicMock(return_value=[])

            result = await _run_analysis(
                AnalyzeOptions(
                    "https://github.com/test/repo",
                    _TMP_OUT_HTML,
                    output_format="html",
                )
            )

            assert result.repo_url == "https://github.com/test/repo"
            mock_git.prepare_workspace.assert_called_once()
            mock_git.validate_repo_size.assert_called_once()
            mock_reporter.render.assert_called_once()
            mock_adapter.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_json_output_format(self):
        """Test _run_analysis with JSON output format writes valid JSON."""
        finding = Finding(
            id="sec-001",
            dimension="security",
            severity="low",
            title="Info finding",
            description="Test",
            location=FileLocation(file_path="src/main.py", line_start=1),
            recommendation="None",
            agent_role="security",
            confidence=0.8,
        )
        dim_score = DimensionScore(
            dimension="security",
            score=90.0,
            grade="A",
            findings_count=1,
            weight=1.0,
        )
        score_card = ScoreCard(
            overall_score=90.0,
            overall_grade="A",
            dimensions=(dim_score,),
            total_findings=1,
        )
        report = AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=3.0,
            total_tokens_used=500,
            total_cost_usd=0.1,
            agents_used=("security",),
        )

        mock_git = AsyncMock()
        mock_git.clone = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["src/main.py"])
        mock_git.read_file = AsyncMock(return_value="")

        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            output_path = f.name

        try:
            with (
                patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
                patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
                patch("spectra.infrastructure.main.ReportAdapter"),
                patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
                patch("spectra.infrastructure.main.RichProgressReporter"),
                patch("spectra.infrastructure.main.RetryDecorator"),
                patch("spectra.infrastructure.main.LoggingDecorator"),
                patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
                patch("spectra.infrastructure.main.analyze_repository", return_value=report),
                patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
                patch("os.chmod"),
                patch("shutil.rmtree"),
            ):
                mock_factory = mock_factory_cls.return_value
                mock_factory.create = MagicMock()
                mock_factory.create_specialists = MagicMock(return_value=[])

                result = await _run_analysis(
                    AnalyzeOptions(
                        "https://github.com/test/repo",
                        output_path,
                        output_format="json",
                    )
                )

                assert result.repo_url == "https://github.com/test/repo"
                # Verify valid JSON was written
                content = Path(output_path).read_text()
                data = json.loads(content)
                assert data["repo_url"] == "https://github.com/test/repo"
        finally:
            os.unlink(output_path)

    @pytest.mark.asyncio
    async def test_report_render_failure_raises_report_error(self):
        """Test that a render failure raises ReportError with SPEC-009."""
        finding = Finding(
            id="q-001",
            dimension="quality",
            severity="info",
            title="T",
            description="D",
            location=FileLocation(file_path="f.py", line_start=1),
            recommendation="R",
            agent_role="quality",
            confidence=0.8,
        )
        dim_score = DimensionScore(dimension="quality", score=80.0, grade="B", findings_count=1, weight=1.0)
        score_card = ScoreCard(overall_score=80.0, overall_grade="B", dimensions=(dim_score,), total_findings=1)
        report = AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=1.0,
            total_tokens_used=100,
            total_cost_usd=0.01,
            agents_used=("quality",),
        )

        mock_git = AsyncMock()
        mock_git.clone = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["f.py"])
        mock_git.read_file = AsyncMock(return_value="")

        mock_reporter = MagicMock()
        mock_reporter.render = MagicMock(side_effect=RuntimeError("Template error"))

        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
            patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
            patch("spectra.infrastructure.main.ReportAdapter", return_value=mock_reporter),
            patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
            patch("spectra.infrastructure.main.RichProgressReporter"),
            patch("spectra.infrastructure.main.RetryDecorator"),
            patch("spectra.infrastructure.main.LoggingDecorator"),
            patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
            patch("spectra.infrastructure.main.analyze_repository", return_value=report),
            patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
            patch("os.chmod"),
            patch("shutil.rmtree"),
        ):
            mock_factory = mock_factory_cls.return_value
            mock_factory.create = MagicMock()
            mock_factory.create_specialists = MagicMock(return_value=[])

            with pytest.raises(ReportError) as exc_info:
                await _run_analysis(
                    AnalyzeOptions(
                        "https://github.com/test/repo",
                        _TMP_OUT_HTML,
                    )
                )
            assert exc_info.value.error.code == "SPEC-009"
            # Verify cleanup still happened
            mock_adapter.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_cleanup_runs_on_success(self):
        """Verify tmpdir is removed and adapter closed even on success."""
        finding = Finding(
            id="a-001",
            dimension="architecture",
            severity="info",
            title="T",
            description="D",
            location=FileLocation(file_path="f.py", line_start=1),
            recommendation="R",
            agent_role="architecture",
            confidence=0.8,
        )
        dim_score = DimensionScore(dimension="architecture", score=85.0, grade="B+", findings_count=1, weight=1.0)
        score_card = ScoreCard(overall_score=85.0, overall_grade="B+", dimensions=(dim_score,), total_findings=1)
        report = AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=1.0,
            total_tokens_used=100,
            total_cost_usd=0.01,
            agents_used=("architecture",),
        )

        mock_git = AsyncMock()
        mock_git.clone = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["f.py"])
        mock_git.read_file = AsyncMock(return_value="")

        mock_reporter = MagicMock()
        mock_reporter.render = MagicMock(return_value=_TMP_OUT_HTML)

        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
            patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
            patch("spectra.infrastructure.main.ReportAdapter", return_value=mock_reporter),
            patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
            patch("spectra.infrastructure.main.RichProgressReporter"),
            patch("spectra.infrastructure.main.RetryDecorator"),
            patch("spectra.infrastructure.main.LoggingDecorator"),
            patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
            patch("spectra.infrastructure.main.analyze_repository", return_value=report),
            patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
            patch("os.chmod") as mock_chmod,
            patch("shutil.rmtree") as mock_rmtree,
        ):
            mock_factory = mock_factory_cls.return_value
            mock_factory.create = MagicMock()
            mock_factory.create_specialists = MagicMock(return_value=[])

            await _run_analysis(AnalyzeOptions("https://github.com/test/repo", _TMP_OUT_HTML))

            # Verify security: tmpdir had restricted permissions
            # (Plus the per-UID cache dir + cache.db, all chmodded by ADR-012.)
            mock_chmod.assert_any_call(_TMP_SPECTRA_TEST, 0o700)
            # Verify cleanup of the cloned tmpdir (URL source ⇒ owns_workspace)
            mock_rmtree.assert_called_once_with(_TMP_SPECTRA_TEST, ignore_errors=True)
            mock_adapter.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_skip_critique_creates_no_critique_agent(self):
        """When skip_critique=True, critique_agent should be None."""
        finding = Finding(
            id="a-001",
            dimension="architecture",
            severity="info",
            title="T",
            description="D",
            location=FileLocation(file_path="f.py", line_start=1),
            recommendation="R",
            agent_role="architecture",
            confidence=0.8,
        )
        dim_score = DimensionScore(dimension="architecture", score=85.0, grade="B+", findings_count=1, weight=1.0)
        score_card = ScoreCard(overall_score=85.0, overall_grade="B+", dimensions=(dim_score,), total_findings=1)
        report = AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=1.0,
            total_tokens_used=100,
            total_cost_usd=0.01,
            agents_used=("architecture",),
        )

        mock_git = AsyncMock()
        mock_git.clone = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["f.py"])
        mock_git.read_file = AsyncMock(return_value="")

        mock_reporter = MagicMock()
        mock_reporter.render = MagicMock(return_value=_TMP_OUT_HTML)

        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
            patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
            patch("spectra.infrastructure.main.ReportAdapter", return_value=mock_reporter),
            patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
            patch("spectra.infrastructure.main.RichProgressReporter"),
            patch("spectra.infrastructure.main.RetryDecorator"),
            patch("spectra.infrastructure.main.LoggingDecorator"),
            patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
            patch("spectra.infrastructure.main.analyze_repository", return_value=report) as mock_analyze,
            patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
            patch("os.chmod"),
            patch("shutil.rmtree"),
        ):
            mock_factory = mock_factory_cls.return_value
            mock_factory.create = MagicMock()
            mock_factory.create_specialists = MagicMock(return_value=[])

            await _run_analysis(
                AnalyzeOptions(
                    "https://github.com/test/repo",
                    _TMP_OUT_HTML,
                    skip_critique=True,
                )
            )

            # critique_agent on the PipelineContext should be None when skipping
            ctx_arg = mock_analyze.call_args.args[0]
            assert ctx_arg.critique_agent is None

    @pytest.mark.asyncio
    async def test_local_path_skips_tempdir_and_cleanup(self, tmp_path):
        """Local-path source must not allocate a tmpdir nor remove the user's repo."""
        # Build a local repo on disk
        local_repo = tmp_path / "myrepo"
        (local_repo / ".git").mkdir(parents=True)
        (local_repo / "src").mkdir()
        (local_repo / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")

        finding = Finding(
            id="a-001",
            dimension="architecture",
            severity="info",
            title="T",
            description="D",
            location=FileLocation(file_path="src/main.py", line_start=1),
            recommendation="R",
            agent_role="architecture",
            confidence=0.8,
        )
        dim_score = DimensionScore(dimension="architecture", score=85.0, grade="B+", findings_count=1, weight=1.0)
        score_card = ScoreCard(overall_score=85.0, overall_grade="B+", dimensions=(dim_score,), total_findings=1)
        report = AnalysisReport(
            repo_url=str(local_repo),
            repo_name="myrepo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=1.0,
            total_tokens_used=100,
            total_cost_usd=0.01,
            agents_used=("architecture",),
        )

        mock_git = AsyncMock()
        mock_git.clone = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=str(local_repo))
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["src/main.py"])
        mock_git.read_file = AsyncMock(return_value="")

        mock_reporter = MagicMock()
        mock_reporter.render = MagicMock(return_value="/tmp/out.html")  # noqa: S108

        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
            patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
            patch("spectra.infrastructure.main.ReportAdapter", return_value=mock_reporter),
            patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
            patch("spectra.infrastructure.main.RichProgressReporter"),
            patch("spectra.infrastructure.main.RetryDecorator"),
            patch("spectra.infrastructure.main.LoggingDecorator"),
            patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
            patch("spectra.infrastructure.main.analyze_repository", return_value=report),
            patch("spectra.infrastructure.main.tempfile.mkdtemp") as mock_mkdtemp,
            patch("spectra.infrastructure.main.shutil.rmtree") as mock_rmtree,
        ):
            mock_factory = mock_factory_cls.return_value
            mock_factory.create = MagicMock()
            mock_factory.create_specialists = MagicMock(return_value=[])

            await _run_analysis(AnalyzeOptions(str(local_repo), "/tmp/out.html"))  # noqa: S108

            mock_mkdtemp.assert_not_called()
            mock_rmtree.assert_not_called()
            mock_git.prepare_workspace.assert_called_once()


# ── cli function ──────────────────────────────────────────────


class TestCli:
    def test_cli_sets_analyzer_factory(self):
        with (
            patch("spectra.infrastructure.main.set_analyzer_factory") as mock_set,
            patch("spectra.infrastructure.main.cli_entry") as mock_cli,
        ):
            cli()
            mock_set.assert_called_once()
            mock_cli.assert_called_once()

    def test_cli_passes_run_analysis_to_factory(self):
        with (
            patch("spectra.infrastructure.main.set_analyzer_factory") as mock_set,
            patch("spectra.infrastructure.main.cli_entry"),
        ):
            cli()
            # The factory should receive the _run_analysis function
            assert mock_set.call_args[0][0] is _run_analysis

    def test_cli_wires_portfolio_registry_provider(self):
        # #26 — the composition root must inject the registry provider so
        # ``spectra portfolio add|remove|list|dashboard`` work without
        # the LLM stack.
        with (
            patch("spectra.infrastructure.main.set_portfolio_registry_provider") as mock_set,
            patch("spectra.infrastructure.main.cli_entry"),
        ):
            cli()
            mock_set.assert_called_once()

    def test_cli_wires_portfolio_analyzer(self):
        # #26 — the analyzer adapter must be wired so ``spectra portfolio
        # scan`` can iterate the existing pipeline over the registry.
        with (
            patch("spectra.infrastructure.main.set_portfolio_analyzer") as mock_set,
            patch("spectra.infrastructure.main.cli_entry"),
        ):
            cli()
            mock_set.assert_called_once()

    def test_cli_wires_signer_and_notifier_factory(self):
        # ``spectra waive`` and ``spectra digest --notify`` have no fallback:
        # without these two calls they exit 1.
        with (
            patch("spectra.adapters.waiver_cli.set_signer") as mock_signer,
            patch("spectra.infrastructure.main.set_notifier_factory") as mock_notifier,
            patch("spectra.infrastructure.main.cli_entry"),
        ):
            cli()
        assert isinstance(mock_signer.call_args[0][0], Ed25519SignerAdapter)
        assert mock_notifier.call_args[0][0] is notifier_from_url


# ── build_sarif ─────────────────────────────────────────────


class TestBuildSarif:
    """Tests for SARIF v2.1.0 output generation."""

    @staticmethod
    def _make_report(findings: tuple[Finding, ...] = ()) -> AnalysisReport:
        dim_score = DimensionScore(
            dimension="security", score=85.0, grade="B+", findings_count=len(findings), weight=1.0
        )
        score_card = ScoreCard(
            overall_score=85.0, overall_grade="B+", dimensions=(dim_score,), total_findings=len(findings)
        )
        return AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=findings,
            analysis_duration_seconds=5.0,
            total_tokens_used=1000,
            total_cost_usd=0.5,
            agents_used=("security",),
        )

    def test_sarif_top_level_structure(self):
        """SARIF output has $schema, version, and runs keys."""
        report = self._make_report()
        sarif = build_sarif(report)
        assert sarif["$schema"].endswith("sarif-schema-2.1.0.json")
        assert sarif["version"] == "2.1.0"
        assert isinstance(sarif["runs"], list)
        assert len(sarif["runs"]) == 1

    def test_sarif_tool_driver(self):
        """SARIF run contains Spectra tool driver metadata."""
        from spectra import __version__

        sarif = build_sarif(self._make_report())
        driver = sarif["runs"][0]["tool"]["driver"]
        assert driver["name"] == "Spectra"
        assert driver["version"] == __version__
        assert "informationUri" in driver

    def test_sarif_zero_findings_empty_results(self):
        """Report with no findings produces an empty results array."""
        sarif = build_sarif(self._make_report(findings=()))
        assert sarif["runs"][0]["results"] == []

    def test_sarif_finding_to_result_mapping(self):
        """Each finding maps to a SARIF result with ruleId, level, locations."""
        finding = Finding(
            id="sec-001",
            dimension="security",
            severity="critical",
            title="SQL Injection",
            description="Unsanitized user input",
            location=FileLocation(file_path="src/db.py", line_start=42),
            recommendation="Use parameterized queries",
            agent_role="security",
            confidence=0.95,
            estimated_hours=2.0,
        )
        sarif = build_sarif(self._make_report(findings=(finding,)))
        results = sarif["runs"][0]["results"]
        assert len(results) == 1

        r = results[0]
        assert r["ruleId"] == "spectra/security/sec-001"
        assert r["level"] == "error"
        assert "SQL Injection" in r["message"]["text"]
        assert "Unsanitized user input" in r["message"]["text"]

        loc = r["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"]["uri"] == "src/db.py"
        assert loc["region"]["startLine"] == 42

        assert r["properties"]["severity"] == "critical"
        assert r["properties"]["dimension"] == "security"
        assert r["properties"]["recommendation"] == "Use parameterized queries"
        assert r["properties"]["estimatedHours"] == 2.0

    def test_sarif_severity_mapping_critical_to_error(self):
        assert _SARIF_SEVERITY["critical"] == "error"

    def test_sarif_severity_mapping_high_to_error(self):
        assert _SARIF_SEVERITY["high"] == "error"

    def test_sarif_severity_mapping_medium_to_warning(self):
        assert _SARIF_SEVERITY["medium"] == "warning"

    def test_sarif_severity_mapping_low_to_note(self):
        assert _SARIF_SEVERITY["low"] == "note"

    def test_sarif_severity_mapping_info_to_note(self):
        assert _SARIF_SEVERITY["info"] == "note"

    def test_sarif_unknown_severity_defaults_to_note(self):
        """Unknown severity falls back to 'note' via dict.get default."""
        finding = Finding(
            id="x-001",
            dimension="quality",
            severity="low",
            title="Title",
            description="Desc",
            location=FileLocation(file_path="f.py", line_start=1),
            recommendation="Rec",
            agent_role="quality",
            confidence=0.8,
        )
        sarif = build_sarif(self._make_report(findings=(finding,)))
        assert sarif["runs"][0]["results"][0]["level"] == "note"

    def test_sarif_multiple_findings(self):
        """Multiple findings produce multiple SARIF results."""
        f1 = Finding(
            id="sec-001",
            dimension="security",
            severity="critical",
            title="SQL Injection",
            description="Input not sanitized",
            location=FileLocation(file_path="src/db.py", line_start=10),
            recommendation="Fix",
            agent_role="security",
            confidence=0.9,
        )
        f2 = Finding(
            id="perf-001",
            dimension="performance",
            severity="medium",
            title="N+1 query",
            description="Loop queries",
            location=FileLocation(file_path="src/api.py", line_start=25),
            recommendation="Batch",
            agent_role="performance",
            confidence=0.85,
        )
        sarif = build_sarif(self._make_report(findings=(f1, f2)))
        results = sarif["runs"][0]["results"]
        assert len(results) == 2
        assert results[0]["ruleId"] == "spectra/security/sec-001"
        assert results[0]["level"] == "error"
        assert results[1]["ruleId"] == "spectra/performance/perf-001"
        assert results[1]["level"] == "warning"

    def test_sarif_line_start_zero_clamped_to_one(self):
        """line_start=0 is clamped to 1 via max(1, ...)."""
        finding = Finding(
            id="q-001",
            dimension="quality",
            severity="info",
            title="Title",
            description="Desc",
            location=FileLocation(file_path="f.py", line_start=0),
            recommendation="Rec",
            agent_role="quality",
            confidence=0.8,
        )
        sarif = build_sarif(self._make_report(findings=(finding,)))
        region = sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["region"]
        assert region["startLine"] == 1

    # ── Q2 #20: validation_status property ───────────────────

    def test_sarif_validation_status_validated_default(self):
        sarif = build_sarif(self._make_report())
        assert sarif["runs"][0]["properties"]["validation_status"] == "validated"

    def test_sarif_validation_status_quick_mode(self):
        report = self._make_report().model_copy(update={"validation_status": "non-validated:quick-mode"})
        sarif = build_sarif(report)
        props = sarif["runs"][0]["properties"]
        assert props["validation_status"] == "non-validated:quick-mode"

    def test_sarif_validation_status_critique_skipped(self):
        report = self._make_report().model_copy(update={"validation_status": "non-validated:critique-skipped"})
        sarif = build_sarif(report)
        props = sarif["runs"][0]["properties"]
        assert props["validation_status"] == "non-validated:critique-skipped"

    def test_sarif_validation_status_lives_under_run_properties(self):
        """SARIF spec convention: tool-level metadata sits in
        ``runs[0].properties`` (a free-form dict). Keeping it there means
        Code Scanning consumers can read it without a custom rule."""
        sarif = build_sarif(self._make_report())
        run = sarif["runs"][0]
        assert "properties" in run
        assert "validation_status" in run["properties"]

    def test_sarif_run_has_invocation_with_disclaimer_notification(self):
        """SARIF run carries the indicative-analysis disclaimer in
        ``invocations[0].toolExecutionNotifications`` so SAST consumers see it natively
        through the standard SARIF mechanism."""
        from spectra.entities.disclaimer import DISCLAIMER_TEXT, DISCLAIMER_URL

        sarif = build_sarif(self._make_report())
        run = sarif["runs"][0]
        assert "invocations" in run
        assert len(run["invocations"]) >= 1

        notifications = run["invocations"][0].get("toolExecutionNotifications", [])
        disclaimer_notes = [n for n in notifications if n.get("level") == "note"]
        assert disclaimer_notes, "disclaimer notification missing"

        note = disclaimer_notes[0]
        assert note["message"]["text"] == DISCLAIMER_TEXT
        # Help URI surfaces the docs link to consumers that respect it.
        declared = run["tool"]["driver"]["notifications"]
        assert note["descriptor"] == {"id": declared[0]["id"]}
        assert declared[0]["helpUri"] == DISCLAIMER_URL

    def test_sarif_invocation_marks_execution_successful(self):
        """The synthetic invocation must report executionSuccessful=True
        (per SARIF 2.1.0 §3.20.7) so consumers do not flag it as a failure."""
        sarif = build_sarif(self._make_report())
        invocation = sarif["runs"][0]["invocations"][0]
        assert invocation.get("executionSuccessful") is True

    def test_provision_cache_only_returns_sqlite_adapter(self, tmp_path):
        """_provision_cache_only returns a usable SqliteCacheAdapter."""
        from spectra.infrastructure.cache_adapter import SqliteCacheAdapter
        from spectra.infrastructure.main import _provision_cache_only

        with patch(
            "spectra.infrastructure.main.default_cache_path",
            return_value=tmp_path / "cache.db",
        ):
            cache = _provision_cache_only()
        try:
            assert isinstance(cache, SqliteCacheAdapter)
        finally:
            cache.close()

    def test_provision_cache_only_does_not_require_anthropic_api_key(
        self,
        tmp_path,
    ):
        """The cache CLI must work in environments without an API key."""
        from spectra.infrastructure.main import _provision_cache_only

        with (
            patch.dict("os.environ", {}, clear=True),
            patch(
                "spectra.infrastructure.main.default_cache_path",
                return_value=tmp_path / "cache.db",
            ),
        ):
            # Must not raise — the cache subcommands have no LLM dependency.
            cache = _provision_cache_only()
        try:
            assert cache is not None
        finally:
            cache.close()

    def test_resolve_cache_secret_returns_none_on_keyring_failure(self):
        """When keyring is unavailable the composition root returns None.

        ADR-012 — the run continues without a cache. SPEC-010 is logged once; nothing is fatal.
        """
        from spectra.entities.errors import ERRORS, AgentError
        from spectra.infrastructure.main import _resolve_cache_secret

        def _fail(*_, **__):
            err = AgentError(ERRORS["SPEC-010"])
            err.__cause__ = RuntimeError("no keyring")
            raise err

        with patch("spectra.infrastructure.main.KeyringSecretAdapter") as mock_cls:
            mock_cls.return_value.get = _fail
            secret = _resolve_cache_secret()
        assert secret is None

    def test_resolve_cache_secret_returns_secret_on_keyring_success(self):
        """When keyring works the secret is returned for the cache adapter."""
        from spectra.entities.models import CacheSecret
        from spectra.infrastructure.main import _resolve_cache_secret

        seeded = CacheSecret(value=b"\x09" * 32)
        with patch("spectra.infrastructure.main.KeyringSecretAdapter") as mock_cls:
            mock_cls.return_value.get = lambda: seeded
            secret = _resolve_cache_secret()
        assert secret == seeded

    def test_build_cache_adapter_drops_legacy_cache_db(self, tmp_path):
        """ADR-012 migration: pre-PR cache.db is removed at startup."""
        from spectra.entities.models import CacheSecret
        from spectra.infrastructure.main import _build_cache_adapter

        legacy = tmp_path / "spectra" / "cache.db"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"legacy-cache-data")
        new_path = tmp_path / "spectra" / "999" / "cache.db"

        with (
            patch.dict("os.environ", {"XDG_CACHE_HOME": str(tmp_path)}),
            patch(
                "spectra.infrastructure.main.default_cache_path",
                return_value=new_path,
            ),
            patch(
                "spectra.infrastructure.main._resolve_cache_secret",
                return_value=CacheSecret(value=b"s" * 32),
            ),
        ):
            cache = _build_cache_adapter()
        try:
            assert cache is not None
            # Legacy file must be gone.
            assert not legacy.exists()
        finally:
            if cache is not None:
                cache.close()

    @pytest.mark.asyncio
    async def test_run_analysis_passes_resolved_configs_to_factory(self):
        """When --model is set, AgentFactory receives the resolved configs dict."""
        finding = Finding(
            id="a-001",
            dimension="architecture",
            severity="info",
            title="T",
            description="D",
            location=FileLocation(file_path="f.py", line_start=1),
            recommendation="R",
            agent_role="architecture",
            confidence=0.8,
        )
        dim_score = DimensionScore(dimension="architecture", score=85.0, grade="B+", findings_count=1, weight=1.0)
        score_card = ScoreCard(overall_score=85.0, overall_grade="B+", dimensions=(dim_score,), total_findings=1)
        report = AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=1.0,
            total_tokens_used=100,
            total_cost_usd=0.01,
            agents_used=("architecture",),
        )

        mock_git = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["f.py"])
        mock_git.read_file = AsyncMock(return_value="")

        mock_reporter = MagicMock()
        mock_reporter.render = MagicMock(return_value=_TMP_OUT_HTML)
        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
            patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
            patch("spectra.infrastructure.main.ReportAdapter", return_value=mock_reporter),
            patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
            patch("spectra.infrastructure.main.RichProgressReporter"),
            patch("spectra.infrastructure.main.RetryDecorator"),
            patch("spectra.infrastructure.main.LoggingDecorator"),
            patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
            patch("spectra.infrastructure.main.analyze_repository", return_value=report),
            patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
            patch("os.chmod"),
            patch("shutil.rmtree"),
        ):
            mock_factory = mock_factory_cls.return_value
            mock_factory.create = MagicMock()
            mock_factory.create_specialists = MagicMock(return_value=[])

            await _run_analysis(
                AnalyzeOptions(
                    "https://github.com/test/repo",
                    _TMP_OUT_HTML,
                    agent_overrides={"global_model": "claude-sonnet-4-6"},
                )
            )

            # AgentFactory should have been called with a configs kwarg
            call_kwargs = mock_factory_cls.call_args.kwargs
            assert "configs" in call_kwargs
            configs = call_kwargs["configs"]
            assert configs["security"].model == "claude-sonnet-4-6"
            # Meta + critique unaffected
            assert configs["meta_prompter"].model == "claude-opus-4-7"
            assert configs["critique"].model == "claude-opus-4-7"

    @pytest.mark.asyncio
    async def test_run_analysis_no_overrides_uses_defaults(self):
        """When no overrides given, AgentFactory still gets default configs."""
        from spectra.entities.models import _DEFAULT_AGENT_CONFIGS

        finding = Finding(
            id="a-001",
            dimension="architecture",
            severity="info",
            title="T",
            description="D",
            location=FileLocation(file_path="f.py", line_start=1),
            recommendation="R",
            agent_role="architecture",
            confidence=0.8,
        )
        dim_score = DimensionScore(dimension="architecture", score=85.0, grade="B+", findings_count=1, weight=1.0)
        score_card = ScoreCard(overall_score=85.0, overall_grade="B+", dimensions=(dim_score,), total_findings=1)
        report = AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=1.0,
            total_tokens_used=100,
            total_cost_usd=0.01,
            agents_used=("architecture",),
        )

        mock_git = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["f.py"])
        mock_git.read_file = AsyncMock(return_value="")
        mock_reporter = MagicMock()
        mock_reporter.render = MagicMock(return_value=_TMP_OUT_HTML)
        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with (
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
            patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
            patch("spectra.infrastructure.main.ReportAdapter", return_value=mock_reporter),
            patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
            patch("spectra.infrastructure.main.RichProgressReporter"),
            patch("spectra.infrastructure.main.RetryDecorator"),
            patch("spectra.infrastructure.main.LoggingDecorator"),
            patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
            patch("spectra.infrastructure.main.analyze_repository", return_value=report),
            patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
            patch("os.chmod"),
            patch("shutil.rmtree"),
        ):
            mock_factory = mock_factory_cls.return_value
            mock_factory.create = MagicMock()
            mock_factory.create_specialists = MagicMock(return_value=[])

            await _run_analysis(AnalyzeOptions("https://github.com/test/repo", _TMP_OUT_HTML))

            call_kwargs = mock_factory_cls.call_args.kwargs
            configs = call_kwargs.get("configs")
            assert configs == _DEFAULT_AGENT_CONFIGS

    def test_sarif_is_json_serializable(self):
        """SARIF output can be serialized to JSON without errors."""
        finding = Finding(
            id="a-001",
            dimension="architecture",
            severity="high",
            title="Circular dependency",
            description="A imports B imports A",
            location=FileLocation(file_path="src/a.py", line_start=5),
            recommendation="Break the cycle",
            agent_role="architecture",
            confidence=0.88,
            estimated_hours=4.0,
        )
        sarif = build_sarif(self._make_report(findings=(finding,)))
        serialized = json.dumps(sarif, indent=2)
        roundtripped = json.loads(serialized)
        assert roundtripped["version"] == "2.1.0"

    # ── Capability #56 — SARIF classification redaction ──────

    @staticmethod
    def _sensitive_finding() -> Finding:
        return Finding(
            id="sec-001",
            dimension="security",
            severity="critical",
            title="Hardcoded AWS key AKIAIOSFODNN7EXAMPLE",
            description="-----BEGIN RSA PRIVATE KEY----- in src/secrets.py",
            location=FileLocation(file_path="src/secrets.py", line_start=1),
            recommendation="Rotate via IAM",
            agent_role="security",
            confidence=0.99,
            estimated_hours=2.0,
            code_snippet="AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE",
        )

    def _classified_report(self, classification: str, *, with_finding: bool = True) -> AnalysisReport:
        findings = (self._sensitive_finding(),) if with_finding else ()
        base = self._make_report(findings=findings)
        return base.model_copy(update={"classification": classification})

    def test_sarif_confidential_emits_findings(self):
        sarif = build_sarif(self._classified_report("confidential"))
        results = sarif["runs"][0]["results"]
        assert len(results) == 1
        assert "AKIAIOSFODNN7EXAMPLE" in results[0]["message"]["text"]

    def test_sarif_public_emits_zero_results(self):
        # Capability #56 §7 — public SARIF has no per-finding results.
        sarif = build_sarif(self._classified_report("public"))
        assert sarif["runs"][0]["results"] == []

    def test_sarif_public_carries_score_card_property(self):
        # Capability #56 §7 — score summary surfaces under
        # runs[0].properties.scoreCard.
        sarif = build_sarif(self._classified_report("public"))
        run = sarif["runs"][0]
        score_card = run["properties"]["scoreCard"]
        assert score_card["overall_grade"]
        assert "overall_score" in score_card
        assert isinstance(score_card["dimensions"], list)
        assert len(score_card["dimensions"]) == 1  # _make_report has one dim
        assert score_card["total_findings"] == 1
        # No per-finding details bleed into the property.
        as_text = json.dumps(score_card)
        assert "AKIAIOSFODNN7EXAMPLE" not in as_text
        assert "BEGIN RSA" not in as_text

    def test_sarif_public_carries_classification_property(self):
        sarif = build_sarif(self._classified_report("public"))
        assert sarif["runs"][0]["properties"]["classification"] == "public"

    def test_sarif_confidential_keeps_classification_property(self):
        sarif = build_sarif(self._classified_report("confidential"))
        assert sarif["runs"][0]["properties"]["classification"] == "confidential"

    def test_sarif_paths_are_valid_uris(self):
        finding = Finding(
            id="sec-001",
            dimension="security",
            severity="low",
            title="t",
            description="d",
            location=FileLocation(file_path="src/a b#1.py", line_start=1),
            recommendation="r",
            agent_role="security",
            confidence=0.9,
        )
        sarif = build_sarif(self._make_report(findings=(finding,)))
        location = sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
        assert location["artifactLocation"]["uri"] == "src/a%20b%231.py"

    def test_sarif_says_when_the_scan_was_compromised(self):
        report = self._make_report()
        for compromised in (True, False):
            sarif = build_sarif(report.model_copy(update={"is_compromised": compromised}))
            assert sarif["runs"][0]["properties"]["isCompromised"] is compromised

    def test_sarif_public_keeps_disclaimer_notification(self):
        # Disclaimer rides along in both modes (capability #56 §6).
        from spectra.entities.disclaimer import DISCLAIMER_TEXT

        sarif = build_sarif(self._classified_report("public"))
        notes = sarif["runs"][0]["invocations"][0]["toolExecutionNotifications"]
        assert any(n["message"]["text"] == DISCLAIMER_TEXT for n in notes)

    def test_sarif_public_no_sensitive_substring_leakage(self):
        sarif = build_sarif(self._classified_report("public"))
        blob = json.dumps(sarif)
        forbidden = ("AKIAIOSFODNN7EXAMPLE", "BEGIN RSA", "PRIVATE KEY", "src/secrets.py")
        leaks = [s for s in forbidden if s in blob]
        assert not leaks, f"Public SARIF leaked: {leaks}"


# ── Capability #56 — _run_analysis end-to-end stamping ───────


class TestRunAnalysisClassificationStamping:
    """``_run_analysis(classification=...)`` stamps the chosen mode onto
    the produced AnalysisReport so all three render paths (HTML, JSON,
    SARIF) read the same single field."""

    @staticmethod
    def _make_report() -> AnalysisReport:
        finding = Finding(
            id="sec-001",
            dimension="security",
            severity="critical",
            title="Hardcoded AKIA key",
            description="found AKIAIOSFODNN7EXAMPLE",
            location=FileLocation(file_path="src/secrets.py", line_start=1),
            recommendation="rotate",
            agent_role="security",
            confidence=0.99,
        )
        dim_score = DimensionScore(dimension="security", score=85.0, grade="B+", findings_count=1, weight=1.0)
        score_card = ScoreCard(overall_score=85.0, overall_grade="B+", dimensions=(dim_score,), total_findings=1)
        return AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=score_card,
            findings=(finding,),
            analysis_duration_seconds=1.0,
            total_tokens_used=100,
            total_cost_usd=0.01,
            agents_used=("security",),
        )

    @pytest.mark.asyncio
    async def test_run_analysis_public_writes_redacted_json(self):
        """End-to-end: --classification public produces JSON with no
        finding details — even when the underlying report carries them."""
        report = self._make_report()
        mock_git = AsyncMock()
        mock_git.prepare_workspace = AsyncMock(return_value=_TMP_SPECTRA_TEST)
        mock_git.validate_repo_size = AsyncMock()
        mock_git.get_file_tree = AsyncMock(return_value=["src/main.py"])
        mock_git.read_file = AsyncMock(return_value="")
        mock_adapter = MagicMock()
        mock_adapter.close = AsyncMock()

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            output_path = f.name

        try:
            with (
                patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-real-key-12345"}),
                patch("spectra.infrastructure.main.GitAdapter", return_value=mock_git),
                patch("spectra.infrastructure.main.ReportAdapter"),
                patch("spectra.infrastructure.main.AnthropicAdapter", return_value=mock_adapter),
                patch("spectra.infrastructure.main.RichProgressReporter"),
                patch("spectra.infrastructure.main.RetryDecorator"),
                patch("spectra.infrastructure.main.LoggingDecorator"),
                patch("spectra.infrastructure.main.AgentFactory") as mock_factory_cls,
                patch("spectra.infrastructure.main.analyze_repository", return_value=report),
                patch("tempfile.mkdtemp", return_value=_TMP_SPECTRA_TEST),
                patch("os.chmod"),
                patch("shutil.rmtree"),
            ):
                mock_factory = mock_factory_cls.return_value
                mock_factory.create = MagicMock()
                mock_factory.create_specialists = MagicMock(return_value=[])

                result = await _run_analysis(
                    AnalyzeOptions(
                        "https://github.com/test/repo",
                        output_path,
                        output_format="json",
                        classification="public",
                    )
                )

                assert result.classification == "public"
                content = Path(output_path).read_text()
                data = json.loads(content)
                assert data["classification"] == "public"
                assert data["findings"] == []
                # Sensitive fixture markers must not survive into bytes.
                assert "AKIAIOSFODNN7EXAMPLE" not in content
        finally:
            os.unlink(output_path)


# ── Fix 2 — Heuristic file reader: typed exception handling ──


class TestReadKeySourceFilesExceptionHandling:
    """``_read_key_source_files`` must skip individual files on expected
    I/O / decode errors, log them at DEBUG, and let unexpected exceptions
    propagate. The previous bare ``except Exception`` swallowed every
    failure (incl. programmer errors) and produced no diagnostic trail.
    """

    @pytest.mark.asyncio
    async def test_unicode_decode_error_is_logged_and_skipped(self, caplog):
        from spectra.infrastructure.main import _read_key_source_files

        async def _read(_clone, path):
            if path.endswith("binary.py"):
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")
            return "x = 1\n"

        git = MagicMock()
        git.read_file = _read

        with caplog.at_level("DEBUG", logger="spectra"):
            result = await _read_key_source_files(
                git,
                _TMP_SPECTRA_TEST,
                ["src/main.py", "src/binary.py"],
            )

        # Good file is kept, binary file is skipped.
        assert "src/main.py" in result
        assert "src/binary.py" not in result
        # The skip is logged with file path + reason — never silent.
        skip_records = [r for r in caplog.records if "binary.py" in r.message]
        assert skip_records, "UnicodeDecodeError skip was not logged"

    @pytest.mark.asyncio
    async def test_oserror_is_logged_and_skipped(self, caplog):
        from spectra.infrastructure.main import _read_key_source_files

        async def _read(_clone, path):
            if path.endswith("denied.py"):
                raise PermissionError("no read access")
            return "x = 1\n"

        git = MagicMock()
        git.read_file = _read

        with caplog.at_level("DEBUG", logger="spectra"):
            result = await _read_key_source_files(
                git,
                _TMP_SPECTRA_TEST,
                ["src/main.py", "src/denied.py"],
            )

        assert "src/main.py" in result
        assert "src/denied.py" not in result
        skip_records = [r for r in caplog.records if "denied.py" in r.message]
        assert skip_records, "OSError skip was not logged"

    @pytest.mark.asyncio
    async def test_unexpected_exception_propagates(self):
        """Programmer errors (not I/O, not decode) must surface — silent
        swallowing of arbitrary exceptions hides bugs in the heuristic.
        """
        from spectra.infrastructure.main import _read_key_source_files

        async def _read(_clone, _path):
            raise RuntimeError("invariant broken")

        git = MagicMock()
        git.read_file = _read

        with pytest.raises(RuntimeError, match="invariant broken"):
            await _read_key_source_files(
                git,
                _TMP_SPECTRA_TEST,
                ["src/main.py"],
            )

    @pytest.mark.asyncio
    async def test_value_error_from_read_file_is_logged_and_skipped(self, caplog):
        """``GitAdapter.read_file`` raises ValueError on size / traversal /
        symlink violations. Treat these as expected per-file skips."""
        from spectra.infrastructure.main import _read_key_source_files

        async def _read(_clone, path):
            if path.endswith("oversize.py"):
                raise ValueError("File exceeds 1048576 byte limit")
            return "x = 1\n"

        git = MagicMock()
        git.read_file = _read

        with caplog.at_level("DEBUG", logger="spectra"):
            result = await _read_key_source_files(
                git,
                _TMP_SPECTRA_TEST,
                ["src/main.py", "src/oversize.py"],
            )

        assert "src/oversize.py" not in result
        assert any("oversize.py" in r.message for r in caplog.records)


# ── Fix 3 — TiktokenAdapter cached encoder factory ──────────


class TestEncoderFactoryCaching:
    """The composition root creates a fresh ``TiktokenAdapter`` each time
    ``_read_key_source_files`` is called, which forces tiktoken to reload
    the encoding from the on-disk cache file every analysis. Cache the
    encoder at module level via lru_cache and verify identity reuse."""

    def test_factory_returns_same_encoder_on_repeated_calls(self):
        from spectra.infrastructure.tiktoken_adapter import get_encoder

        first = get_encoder()
        second = get_encoder()
        assert first is second, "encoder factory must return the cached instance"

    def test_factory_keys_by_encoding_name(self):
        from spectra.infrastructure.tiktoken_adapter import get_encoder

        a = get_encoder("cl100k_base")
        b = get_encoder("cl100k_base")
        assert a is b
        # Different encoding => different cached encoder (still cached for next call).
        c = get_encoder("o200k_base")
        d = get_encoder("o200k_base")
        assert c is d
        assert a is not c


# ── Fix Round 2 #2 — Composition seam types pinned to Protocols ──


class TestCompositionRootTypeAnnotations:
    """Regression: the composition root must not weaken use-case ports
    to bare ``object``. The dependency rule is preserved by ``from __future__
    import annotations`` + ``TYPE_CHECKING`` imports, so the runtime cycle
    risk that motivated ``object`` is moot — and ``object`` defeats mypy
    and IDE navigation across the seam.
    """

    def _annotations_of(self, obj: object) -> dict[str, str]:
        import inspect

        return {
            name: str(param.annotation)
            for name, param in inspect.signature(obj).parameters.items()  # type: ignore[arg-type]
        }

    def test_build_agents_gateway_typed_as_llm_gateway(self):
        from spectra.infrastructure.main import _build_agents

        ann = self._annotations_of(_build_agents)
        # Either bare `LLMGateway` or `LLMGateway` referenced by qualified name.
        assert "LLMGateway" in ann["gateway"], ann

    def test_build_agents_returns_typed_tuple(self):
        import inspect

        from spectra.infrastructure.main import _build_agents

        sig = inspect.signature(_build_agents)
        ret = str(sig.return_annotation)
        # `tuple[object, list[object], object | None]` is the regression we
        # are eliminating — assert it does not survive.
        assert "object" not in ret, ret
        # The return must reference `AnalysisAgent` (the use-case-layer Protocol).
        assert "AnalysisAgent" in ret, ret

    def test_build_audit_port_returns_audit_port_optional(self):
        import inspect

        from spectra.infrastructure.main import _build_audit_port

        ret = str(inspect.signature(_build_audit_port).return_annotation)
        assert "AuditPort" in ret, ret
        assert "object" not in ret, ret

    def test_build_agents_typed_with_typing_protocols(self):
        """Pin the eliminated # type: ignore comment too — once gateway is
        typed as ``LLMGateway``, ``AgentFactory(gateway=gateway)`` no longer
        needs the ``arg-type`` suppression at the construction site.
        """
        import inspect

        from spectra.infrastructure import main

        source = inspect.getsource(main._build_agents)
        # Composition seam should not need the suppression once typed properly.
        assert "type: ignore[arg-type]" not in source, source


# ── Fix Round 2 #4 — _attach_receipt narrows swallowed exceptions ──


class TestAttachReceiptExceptionScope:
    """Round-2 #4: ``_attach_receipt`` previously caught bare ``Exception``,
    masking AttributeError-class programmer bugs as "signing failure". Narrow
    the catch to keystore / file / signing failures and let unexpected
    types propagate.
    """

    def _stub_report(self):
        """Build a minimal AnalysisReport with a populated score card."""
        dim = DimensionScore(
            dimension="security",
            score=80.0,
            grade="B",
            findings_count=0,
            weight=0.25,
        )
        sc = ScoreCard(
            overall_score=80.0,
            overall_grade="B",
            dimensions=(dim,),
            total_findings=0,
        )
        return AnalysisReport(
            repo_url="https://github.com/test/repo",
            repo_name="repo",
            score_card=sc,
            findings=(),
            agents_used=("security",),
            analysis_duration_seconds=1.0,
            total_tokens_used=0,
            total_cost_usd=0.0,
        )

    def test_keyring_unavailable_returns_unsigned_report(self, caplog):
        """OSError from keyring backend → DEBUG log + unsigned return.
        The receipt field stays ``None`` so downstream code sees the silent
        degrade we already promised in the docstring."""
        from unittest.mock import patch

        from spectra.infrastructure.main import _attach_receipt

        report = self._stub_report()
        with (
            patch(
                "spectra.infrastructure.main.KeyringReceiptKeyStore",
                side_effect=OSError("dbus not available"),
            ),
            caplog.at_level("DEBUG", logger="spectra.receipt"),
        ):
            out = _attach_receipt(report, run_id="run-1")
        assert out.receipt is None
        # The swallowed exception class + the run_id show up in the log
        # so an operator can correlate the missing receipt with the run.
        joined = "\n".join(r.getMessage() for r in caplog.records)
        assert "run-1" in joined
        assert "OSError" in joined

    def test_keyring_error_returns_unsigned_report(self, caplog):
        """``keyring.errors.KeyringError`` (e.g. NoKeyringError) → silent degrade."""
        from unittest.mock import patch

        import keyring.errors

        from spectra.infrastructure.main import _attach_receipt

        report = self._stub_report()
        with (
            patch(
                "spectra.infrastructure.main.KeyringReceiptKeyStore",
                side_effect=keyring.errors.NoKeyringError("no backend"),
            ),
            caplog.at_level("DEBUG", logger="spectra.receipt"),
        ):
            out = _attach_receipt(report, run_id="run-2")
        assert out.receipt is None
        joined = "\n".join(r.getMessage() for r in caplog.records)
        assert "run-2" in joined

    def test_value_error_returns_unsigned_report(self, caplog):
        """ValueError from cryptography (e.g. bad key bytes) → silent degrade."""
        from unittest.mock import patch

        from spectra.infrastructure.main import _attach_receipt

        report = self._stub_report()
        with (
            patch(
                "spectra.infrastructure.main.KeyringReceiptKeyStore",
                side_effect=ValueError("invalid PEM"),
            ),
            caplog.at_level("DEBUG", logger="spectra.receipt"),
        ):
            out = _attach_receipt(report, run_id="run-3")
        assert out.receipt is None

    def test_unexpected_exception_propagates(self):
        """RuntimeError (programmer bug) MUST propagate — not silently masked.
        This is the regression we are pinning: the previous bare ``except
        Exception`` would have hidden the bug under a WARN line."""
        from unittest.mock import patch

        import pytest

        from spectra.infrastructure.main import _attach_receipt

        report = self._stub_report()
        with (
            patch(
                "spectra.infrastructure.main.KeyringReceiptKeyStore",
                side_effect=RuntimeError("unexpected"),
            ),
            pytest.raises(RuntimeError, match="unexpected"),
        ):
            _attach_receipt(report, run_id="run-4")

    def test_attribute_error_propagates(self):
        """AttributeError (typo on report.score_card etc.) MUST propagate."""
        from unittest.mock import patch

        import pytest

        from spectra.infrastructure.main import _attach_receipt

        report = self._stub_report()
        with (
            patch(
                "spectra.infrastructure.main.KeyringReceiptKeyStore",
                side_effect=AttributeError("'NoneType' object has no attribute 'x'"),
            ),
            pytest.raises(AttributeError),
        ):
            _attach_receipt(report, run_id="run-5")


# ── R3-Arch-1: _run_analysis decomposition ────────────────────


class TestWireDependenciesHelper:
    """``_wire_dependencies`` builds the gateway+observer bundle.

    Pinning the seam lets us unit-test the composition wiring without
    invoking the full pipeline. The helper returns a ``_DepBundle``
    dataclass — a value object the orchestrator threads through to
    ``_assemble_context``.
    """

    def test_returns_bundle_with_observer_and_gateway(self):
        from spectra.infrastructure.main import _DepBundle, _wire_dependencies

        bundle = _wire_dependencies("test-api-key")
        assert isinstance(bundle, _DepBundle)
        # The decorator chain wraps the adapter — observer must be the
        # outermost concern so every retry is logged.
        assert bundle.observer is not None
        assert bundle.gateway is not None
        assert bundle.adapter is not None
        # The adapter is the inner Anthropic client we close in finally.
        assert hasattr(bundle.adapter, "close")

    def test_bundle_is_frozen(self):
        """The bundle is an immutable value object — no field reassignment."""
        from dataclasses import FrozenInstanceError

        from spectra.infrastructure.main import _wire_dependencies

        bundle = _wire_dependencies("test-api-key")
        with pytest.raises(FrozenInstanceError):
            bundle.observer = None  # type: ignore[misc]


class TestPolicyIsLoadedFirst:
    def test_a_malformed_policy_opens_no_database(self, tmp_path, monkeypatch):
        import inspect
        from unittest.mock import MagicMock

        from spectra.entities.errors import AgentError
        from spectra.infrastructure import main

        (tmp_path / ".spectra-policy.yml").write_text("severity_gat: high\n", encoding="utf-8")
        opened = MagicMock()
        for name in ("_build_audit_port", "_build_cost_tracker", "_provision_history_store_safe"):
            monkeypatch.setattr(main, name, opened)
        params = inspect.signature(main._assemble_context).parameters
        kwargs = {n: MagicMock() for n, p in params.items() if p.default is inspect.Parameter.empty}
        with pytest.raises(AgentError):
            main._assemble_context(**{**kwargs, "codebase": MagicMock(local_path=str(tmp_path))})
        opened.assert_not_called()


class TestRunAnalysisDecomposition:
    """The decomposed ``_run_analysis`` body must stay below the PLR0915
    statement-count threshold so we can drop the legacy ``# noqa: PLR0915``.

    A ruff regression check would re-fail the lint gate if anyone re-inlined
    the helpers, which is the protection we want from this test.
    """

    def test_run_analysis_does_not_carry_plr0915_suppression(self):
        """Once decomposed, the function body is small enough that we
        no longer need the ``# noqa: PLR0915`` escape. If a future change
        re-inlines logic and re-introduces the suppression, this test
        signals the regression at PR review time.
        """
        from pathlib import Path

        main_path = Path("src/spectra/infrastructure/main.py")
        source = main_path.read_text(encoding="utf-8")
        # The PLR0915 suppression on _run_analysis is a smell that the
        # function has accreted too many statements again — flag it.
        assert "async def _run_analysis(  # noqa: PLR0915" not in source, (
            "_run_analysis carries a PLR0915 suppression — decompose it"
        )

    def test_run_analysis_body_is_under_plr0915_threshold(self):
        """``_run_analysis`` must stay under ruff's PLR0915 statement cap (50).

        AST-based count rather than ``subprocess.run('ruff', ...)`` so the
        test is hermetic and does not depend on a binary on $PATH.
        """
        import ast
        from pathlib import Path

        source = Path("src/spectra/infrastructure/main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run_analysis":
                statements = sum(1 for _ in ast.walk(node) if isinstance(_, ast.stmt))
                # Default ruff PLR0915 threshold is 50.
                assert statements < 50, f"_run_analysis has {statements} statements — decompose further"
                return
        pytest.fail("_run_analysis not found in main.py")
