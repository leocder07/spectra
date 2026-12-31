"""Tests for the ``--notify-webhook`` and ``--no-drift-alert`` CLI flags."""

from __future__ import annotations

from unittest.mock import AsyncMock

from typer.testing import CliRunner

from spectra.adapters.analyze_options import AnalyzeOptions
from spectra.adapters.cli_controller import app, set_analyzer_factory

_REPO = "https://github.com/octocat/spoon-knife"
_WEBHOOK = "https://hooks.slack.com/services/T0/B0/SECRET"


def _options_for(*flags: str) -> AnalyzeOptions:
    """Run ``analyze`` with ``flags`` and return the options it asked for."""
    factory = AsyncMock(return_value=None)
    set_analyzer_factory(factory)
    CliRunner().invoke(app, ["analyze", _REPO, *flags])
    options = factory.call_args.args[0]
    assert isinstance(options, AnalyzeOptions)
    return options


def test_notify_webhook_flag_passed_to_analyzer() -> None:
    assert _options_for("--notify-webhook", _WEBHOOK).notify_webhook == _WEBHOOK


def test_no_drift_alert_flag_passed_to_analyzer() -> None:
    assert _options_for("--no-drift-alert").no_drift_alert is True


def test_notify_defaults_to_none_when_flag_absent() -> None:
    options = _options_for()
    assert options.notify_webhook is None
    assert options.no_drift_alert is False
