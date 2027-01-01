"""``spectra ai-lint`` command — keyless, offline checks of AI agents in CI.

Layer 3. The composition root injects the runner (``set_ai_lint_runner``)
so this module never imports infrastructure.

Exit codes: 0 clean or below ``--fail-on``; 1 gate failed; 2 usage or I/O error.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import typer
from rich.console import Console

from spectra.adapters.ai_lint_presenter import render_json, render_sarif, render_text
from spectra.adapters.brand import RED
from spectra.adapters.safe_write import write_output
from spectra.entities.ai_lint import AgentScanReport

if TYPE_CHECKING:
    from collections.abc import Callable

console = Console()

_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_FORMATS = ("text", "json", "sarif")
_FAIL_ON = ("none", "critical", "high", "medium", "low")
_EXIT_GATE = 1
_EXIT_USAGE = 2

_runner: Callable[[str], AgentScanReport] | None = None


def set_ai_lint_runner(runner: Callable[[str], AgentScanReport]) -> None:
    """Inject the function that scans a directory (composition root only)."""
    global _runner  # noqa: PLW0603 — composition-root seam, same pattern as set_verifier
    _runner = runner


def ai_lint_command(
    path: Path = typer.Argument(Path("."), help="Repository directory to scan"),  # noqa: B008
    output_format: str = typer.Option("text", "--format", "-f", help="text, json or sarif"),
    output: Path | None = typer.Option(None, "--output", "-o", help="Write json/sarif here"),  # noqa: B008
    fail_on: str = typer.Option("none", "--fail-on", help="Exit 1 at or above: critical, high, medium, low"),
) -> None:
    """Check workflows and agent files for untrusted text reaching AI agents (no API key)."""
    _validate(path, output_format, fail_on)
    if _runner is None:
        _usage_error("not initialized: run via the spectra entry point")
    try:
        report = _runner(str(path))
    except OSError as exc:
        _usage_error(f"cannot scan {path}: {exc.strerror or type(exc).__name__}")
    _emit(report, output_format, output)
    if _gate_failed(report, fail_on):
        raise typer.Exit(code=_EXIT_GATE)


def _validate(path: Path, output_format: str, fail_on: str) -> None:
    if not path.is_dir():
        _usage_error(f"{path} is not a directory: pass a repository path")
    if output_format not in _FORMATS:
        _usage_error(f"unknown format {output_format!r}: use text, json or sarif")
    if fail_on not in _FAIL_ON:
        _usage_error(f"unknown --fail-on {fail_on!r}: use none, critical, high, medium or low")


def _usage_error(message: str) -> NoReturn:
    console.print(f"[{RED}]✗[/] ai-lint: {message}")
    raise typer.Exit(code=_EXIT_USAGE)


def _emit(report: AgentScanReport, output_format: str, output: Path | None) -> None:
    if output_format == "text":
        render_text(report, console)
        return
    body = render_json(report) if output_format == "json" else render_sarif(report)
    if output is None:
        console.out(body, highlight=False)
        return
    try:
        write_output(output, body + "\n")
    except OSError as exc:
        _usage_error(f"cannot write {output}: {exc.strerror}")


def _gate_failed(report: AgentScanReport, fail_on: str) -> bool:
    if fail_on == "none":
        return False
    threshold = _SEVERITY_RANK[fail_on]
    return any(_SEVERITY_RANK[f.severity] <= threshold for f in report.findings)


__all__ = ["ai_lint_command", "set_ai_lint_runner"]
