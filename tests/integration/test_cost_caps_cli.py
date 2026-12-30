"""The cost caps through the real CLI and wiring; only the agents' API calls are stubbed."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spectra.adapters.cli_controller import app, set_analyzer_factory
from spectra.entities.errors import ERRORS, SpectraRetryError
from spectra.entities.models import AgentOutput
from spectra.infrastructure import main
from spectra.infrastructure.agents.base_agent import BaseAgent
from spectra.infrastructure.agents.meta_prompter import MetaPrompter

_ROLES = ("architecture", "security", "quality", "documentation", "dependency", "performance")
_PLAN = json.dumps({"focus_areas": [{"agent": r, "files": ["app.py"]} for r in _ROLES]})


async def _stub_run(self: BaseAgent, _prompt: str, **_kwargs: object) -> AgentOutput:
    """Every specialist costs $1.14, as in the live run that went past its cap."""
    planner = self.role == "meta_prompter"
    return AgentOutput(
        agent_role=self.role,
        findings=(),
        tokens_used=4_000 if planner else 103_636,
        duration_seconds=0.0,
        raw_response=_PLAN if planner else "{}",
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in ("XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "HOME"):
        monkeypatch.setenv(var, str(tmp_path / "home"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(BaseAgent, "run", _stub_run)
    monkeypatch.setattr(MetaPrompter, "run", _stub_run)
    set_analyzer_factory(main._run_analysis)
    path = tmp_path / "repo"
    path.mkdir()
    (path / "app.py").write_text("x = 1\n", encoding="utf-8")
    # The capped run misses performance; the policy must not cost us the report.
    (path / ".spectra-policy.yml").write_text("version: 1\nrequired_dimensions: [performance]\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S603, S607
    return path


def _analyze(repo: Path, *flags: str) -> tuple[int, str, Path]:
    out = repo.parent / "report.json"
    args = ["analyze", str(repo), "--format", "json", "--output", str(out), "--no-memory", *flags]
    result = CliRunner().invoke(app, args)
    return result.exit_code, result.output, out


@pytest.mark.parametrize("path_flags", [(), ("--no-cache",), ("--force",)])
def test_run_cap_writes_a_partial_report_and_exits_1(repo: Path, path_flags: tuple[str, ...]) -> None:
    code, output, out = _analyze(repo, "--max-cost-usd", "5", *path_flags)
    report = json.loads(next(out.parent.glob("report*.json")).read_text(encoding="utf-8"))
    assert code == 1
    assert "SPEC-014" in output
    assert "SPEC-007" not in output  # skipped is not failed
    assert report["total_cost_usd"] <= 5.0
    assert report["cost_stop"]["skipped_agents"] == ["dependency", "performance", "critique"]
    assert report["agents_used"] == ["architecture", "security", "quality", "documentation"]


def test_hour_cap_carries_over_to_the_next_run(repo: Path) -> None:
    first, output, _ = _analyze(repo, "--force", "--max-cost-per-hour", "9")
    assert first == 0, output
    second, output, _ = _analyze(repo, "--force", "--max-cost-per-hour", "9")
    assert second == 1
    assert "--max-cost-per-hour" in output


@pytest.mark.parametrize(
    ("broken", "code", "expected"),
    [(1, 0, "missing dimensions: architecture"), (2, 1, "SPEC-007"), (6, 1, "SPEC-007")],
)
def test_failed_agents_are_not_reported_as_a_cost_stop(
    repo: Path, monkeypatch: pytest.MonkeyPatch, broken: int, code: int, expected: str
) -> None:
    (repo / ".spectra-policy.yml").unlink()

    async def _run(self: BaseAgent, prompt: str) -> AgentOutput:
        if self.role in _ROLES[:broken]:
            raise SpectraRetryError(ERRORS["SPEC-002"])
        return await _stub_run(self, prompt)

    monkeypatch.setattr(BaseAgent, "run", _run)
    exit_code, output, _ = _analyze(repo, "--max-cost-usd", "50")
    assert exit_code == code, output
    assert expected in " ".join(output.split())
    assert "SPEC-014" not in output


def test_failed_agent_and_cost_stop_together(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run(self: BaseAgent, prompt: str) -> AgentOutput:
        if self.role == "architecture":
            raise SpectraRetryError(ERRORS["SPEC-002"])
        return await _stub_run(self, prompt)

    monkeypatch.setattr(BaseAgent, "run", _run)
    code, output, out = _analyze(repo, "--max-cost-usd", "4")
    report = json.loads(next(out.parent.glob("report*.json")).read_text(encoding="utf-8"))
    assert code == 1
    assert "SPEC-014" in output
    assert "SPEC-002" in output  # the failure is still explained
    assert "architecture" in report["degraded_dimensions"]
    assert "architecture" not in report["cost_stop"]["skipped_agents"]
