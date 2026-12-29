"""``--check-deps`` is opt-in at the CLI, because it sends package names out."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from spectra.adapters import cli_controller


@pytest.mark.parametrize(
    ("args", "expected"),
    [([], (False, ())), (["--check-deps", "--check-deps-exclude", "@acme/*"], (True, ("@acme/*",)))],
)
def test_cli_flag_is_off_by_default(
    args: list[str], expected: tuple[bool, tuple[str, ...]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(cli_controller, "_print_summary", lambda *_: None)
    analyzer = AsyncMock(return_value=SimpleNamespace(findings=()))
    monkeypatch.setattr(cli_controller, "_analyzer_factory", analyzer)
    result = CliRunner().invoke(cli_controller.app, ["analyze", str(tmp_path), *args])
    assert result.exit_code == 0, result.output
    kwargs = analyzer.call_args.kwargs
    assert (kwargs["check_deps"], kwargs["check_deps_exclude"]) == expected


def test_cli_rejects_exclude_without_the_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(cli_controller, "_analyzer_factory", AsyncMock())
    result = CliRunner().invoke(cli_controller.app, ["analyze", str(tmp_path), "--check-deps-exclude", "x"])
    assert result.exit_code == 1
    assert "no effect without --check-deps" in result.output
