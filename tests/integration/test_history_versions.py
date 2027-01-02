"""History rows name the models and prompts a scan used, through the real CLI and wiring."""

from __future__ import annotations

import asyncio
import json
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spectra.adapters.cli_controller import app, set_analyzer_factory
from spectra.entities.models import AgentOutput, ReportSummary
from spectra.infrastructure import main
from spectra.infrastructure.agents.base_agent import BaseAgent
from spectra.infrastructure.agents.meta_prompter import MetaPrompter
from spectra.use_cases.repo_identity import repo_identity

_ROLES = ("architecture", "security", "quality", "documentation", "dependency", "performance")
_PLAN = json.dumps({"focus_areas": [{"agent": role, "files": ["app.py"]} for role in _ROLES]})


async def _stub_run(self: BaseAgent, _prompt: str, **_kwargs: object) -> AgentOutput:
    raw = _PLAN if self.role == "meta_prompter" else "{}"
    return AgentOutput(agent_role=self.role, findings=(), tokens_used=1, duration_seconds=0.0, raw_response=raw)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in ("XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "HOME"):
        monkeypatch.setenv(var, str(tmp_path / "home"))
    monkeypatch.setenv("SPECTRA_HISTORY_BACKEND", "sqlite")
    monkeypatch.delenv("SPECTRA_POSTGRES_URL", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(BaseAgent, "run", _stub_run)
    monkeypatch.setattr(MetaPrompter, "run", _stub_run)
    set_analyzer_factory(main._run_analysis)
    path = tmp_path / "repo"
    path.mkdir()
    (path / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S603, S607
    return path


def _saved_scan(repo: Path, *flags: str) -> ReportSummary:
    args = ["analyze", str(repo), "--output", str(repo.parent / "r.html"), "--no-memory", *flags]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    with closing(main._provision_history_store()) as store:
        saved = asyncio.run(store.latest(repo_identity(str(repo))))
    assert saved is not None
    return saved


def test_a_scan_saves_its_models_and_prompt_digest(repo: Path) -> None:
    saved = _saved_scan(repo, "--quick")
    assert saved.model_versions == "claude-opus-4-7"
    assert saved.prompt_versions == main._composite_prompt_versions()


def test_a_model_override_is_saved(repo: Path) -> None:
    saved = _saved_scan(repo, "--quick", "--security-model", "claude-sonnet-4-6")
    assert saved.model_versions == "claude-opus-4-7|claude-sonnet-4-6"


def test_a_skipped_critique_model_is_not_saved(repo: Path) -> None:
    flags = ("--critique-model", "claude-sonnet-4-6")
    assert _saved_scan(repo, "--quick", *flags).model_versions == "claude-opus-4-7"
    assert _saved_scan(repo, "--force", *flags).model_versions == "claude-opus-4-7|claude-sonnet-4-6"
