"""CLI tests for ``spectra ai-lint``: exit codes and output formats."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spectra.adapters import ai_lint_cli
from spectra.adapters.cli_controller import app
from spectra.infrastructure.ai_lint_source import FileAgentSource
from spectra.use_cases.ai_lint import lint_repository

runner = CliRunner()

RISKY = """
on: pull_request_target
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: anthropics/claude-code-action@v1
"""


@pytest.fixture(autouse=True)
def _wire() -> None:
    ai_lint_cli.set_ai_lint_runner(lambda root: lint_repository(FileAgentSource(), root))


def _repo(tmp_path: Path, workflow: str | None = RISKY) -> Path:
    if workflow is not None:
        wf = tmp_path / ".github" / "workflows" / "ai.yml"
        wf.parent.mkdir(parents=True)
        wf.write_text(workflow, encoding="utf-8")
    return tmp_path


def test_empty_repo_exits_zero(tmp_path: Path) -> None:
    result = runner.invoke(app, ["ai-lint", str(_repo(tmp_path, None)), "--fail-on", "low"])
    assert result.exit_code == 0
    assert "0 finding(s)" in result.output


def test_fail_on_high_exits_one(tmp_path: Path) -> None:
    result = runner.invoke(app, ["ai-lint", str(_repo(tmp_path)), "--fail-on", "high"])
    assert result.exit_code == 1
    assert "ai-workflow-privileged-trigger" in result.output


def test_default_fail_on_none_never_gates(tmp_path: Path) -> None:
    assert runner.invoke(app, ["ai-lint", str(_repo(tmp_path))]).exit_code == 0


def test_fail_on_critical_ignores_high(tmp_path: Path) -> None:
    assert runner.invoke(app, ["ai-lint", str(_repo(tmp_path)), "--fail-on", "critical"]).exit_code == 0


def test_bad_arguments_exit_two(tmp_path: Path) -> None:
    assert runner.invoke(app, ["ai-lint", str(tmp_path / "missing")]).exit_code == 2
    assert runner.invoke(app, ["ai-lint", str(tmp_path), "--format", "xml"]).exit_code == 2
    assert runner.invoke(app, ["ai-lint", str(tmp_path), "--fail-on", "severe"]).exit_code == 2


def test_sarif_output_shape(tmp_path: Path) -> None:
    out = tmp_path / "ai-lint.sarif"
    result = runner.invoke(app, ["ai-lint", str(_repo(tmp_path)), "--format", "sarif", "-o", str(out)])
    assert result.exit_code == 0
    log = json.loads(out.read_text(encoding="utf-8"))
    run = log["runs"][0]
    assert log["version"] == "2.1.0"
    assert run["tool"]["driver"]["name"] == "spectra-ai-lint"
    rule_ids = {r["id"] for r in run["tool"]["driver"]["rules"]}
    first = run["results"][0]
    assert first["ruleId"] in rule_ids
    assert first["level"] == "error"
    assert first["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == ".github/workflows/ai.yml"
    assert first["locations"][0]["physicalLocation"]["region"]["startLine"] == 2


def test_json_output_to_stdout(tmp_path: Path) -> None:
    result = runner.invoke(app, ["ai-lint", str(_repo(tmp_path)), "--format", "json"])
    payload = json.loads(result.output)
    assert payload["files_scanned"] == 1
    assert payload["findings"][0]["severity"] == "high"


def test_rich_markup_in_paths_is_escaped(tmp_path: Path) -> None:
    md = tmp_path / ".cursor" / "rules" / "[bold red]x[/].md"
    md.parent.mkdir(parents=True)
    md.write_text("hidden‮chars\n", encoding="utf-8")
    result = runner.invoke(app, ["ai-lint", str(tmp_path)])
    assert "[bold red]x[/].md" in result.output


def test_sarif_uri_is_percent_encoded(tmp_path: Path) -> None:
    md = tmp_path / "docs" / "#draft" / "AGENTS.md"
    md.parent.mkdir(parents=True)
    md.write_text("x\u202ey\n", encoding="utf-8")
    result = runner.invoke(app, ["ai-lint", str(tmp_path), "--format", "json"])
    assert result.exit_code == 0
    out = tmp_path / "o.sarif"
    runner.invoke(app, ["ai-lint", str(tmp_path), "--format", "sarif", "-o", str(out)])
    uri = json.loads(out.read_text(encoding="utf-8"))["runs"][0]["results"][0]["locations"][0]
    assert uri["physicalLocation"]["artifactLocation"]["uri"] == "docs/%23draft/AGENTS.md"


def test_wrapping_cannot_create_a_workflow_command(tmp_path: Path) -> None:
    # 80 columns would otherwise break the line right before "::stop-commands".
    padding = "a " * 40
    step = f'      - uses: anthropics/claude-code-action@v1\n        with:\n          prompt: "{padding}'
    text = "on: pull_request\njobs:\n  r:\n    runs-on: x\n    steps:\n" + step
    text += '::stop-commands::x ##[add-mask]y ${{ github.event.pull_request.title }}"\n'
    result = runner.invoke(app, ["ai-lint", str(_repo(tmp_path, text))])
    assert "::stop-commands" in result.output
    assert not any(line.lstrip().startswith("::") for line in result.output.splitlines())
    assert "##[" not in result.output


def test_unreadable_folder_exits_two(tmp_path: Path) -> None:
    def fail(_root: str) -> None:
        raise PermissionError(13, "Permission denied")

    ai_lint_cli.set_ai_lint_runner(fail)
    result = CliRunner().invoke(app, ["ai-lint", str(tmp_path)])
    assert result.exit_code == 2
    assert "Permission denied" in " ".join(result.output.split())
