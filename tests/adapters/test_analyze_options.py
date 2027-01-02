"""Tests for the options object handed from the CLI to the pipeline."""

from __future__ import annotations

from dataclasses import fields
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from spectra.adapters.analyze_options import AnalyzeOptions
from spectra.adapters.cli_controller import app, set_analyzer_factory

_REPO = "https://github.com/test/repo"

_FLAGS: dict[str, tuple[list[str], object]] = {
    "skip_critique": (["--quick"], True),
    "output_format": (["--format", "json"], "json"),
    "force": (["--force"], True),
    "no_cache": (["--no-cache"], True),
    "agent_overrides": (["--security-model", "claude-sonnet-4-6"], None),
    "honor_gitignore": (["--no-gitignore"], False),
    "allow_secrets": (["--allow-secrets"], True),
    "audit_sink": (["--audit-sink", "stdout"], "stdout"),
    "classification": (["--classification", "public"], "public"),
    "max_cost_usd": (["--max-cost-usd", "3"], 3.0),
    "max_cost_per_hour": (["--max-cost-per-hour", "4"], 4.0),
    "cache_remote": (["--cache-remote", "redis://a"], "redis://a"),
    "otel_endpoint": (["--otel-endpoint", "http://b"], "http://b"),
    "team": (["--team", "payments"], "payments"),
    "rate_limit_rpm": (["--rate-limit-rpm", "7"], 7),
    "rate_coordinator_url": (["--rate-coordinator", "redis://c"], "redis://c"),
    "notify_webhook": (["--notify-webhook", "https://hooks.slack.com/x"], "https://hooks.slack.com/x"),
    "no_drift_alert": (["--no-drift-alert"], True),
    "memory_dir": (["--memory-dir", "/m"], "/m"),
    "no_memory": (["--no-memory"], True),
    "check_deps": (["--check-deps"], True),
    "check_deps_exclude": (["--check-deps", "--check-deps-exclude", "@acme/*"], ("@acme/*",)),
}
# The CLI refuses these flags without the option they depend on.
_NEEDS: dict[str, set[str]] = {"check_deps_exclude": {"check_deps"}}


def _options_for(flags: list[str]) -> AnalyzeOptions:
    factory = AsyncMock(return_value=None)
    set_analyzer_factory(factory)
    result = CliRunner().invoke(app, ["analyze", _REPO, *flags])
    assert factory.call_args is not None, result.output
    options = factory.call_args.args[0]
    assert isinstance(options, AnalyzeOptions)
    return options


def test_every_option_has_a_flag_in_this_test() -> None:
    names = {field.name for field in fields(AnalyzeOptions)}
    assert names - {"repo_url", "output_path"} == set(_FLAGS)


@pytest.mark.parametrize("name", sorted(_FLAGS))
def test_a_flag_sets_its_own_option_and_no_other(name: str) -> None:
    flags, expected = _FLAGS[name]
    default, options = _options_for([]), _options_for(flags)
    changed = {f.name for f in fields(AnalyzeOptions) if getattr(options, f.name) != getattr(default, f.name)}
    # The file name carries the classification.
    assert changed - {"output_path"} == {name} | _NEEDS.get(name, set())
    if expected is not None:
        assert getattr(options, name) == expected


def test_the_defaults_match_the_cli_defaults() -> None:
    options = _options_for([])
    assert options == AnalyzeOptions(_REPO, options.output_path, agent_overrides=options.agent_overrides)


def test_the_repr_hides_urls_that_can_carry_a_secret() -> None:
    names = ("audit_sink", "cache_remote", "otel_endpoint", "rate_coordinator_url", "notify_webhook")
    for name in ("repo_url", *names):
        values = {"repo_url": _REPO, "output_path": "out.html", name: "redis://user:hunter2@host"}
        assert "hunter2" not in repr(AnalyzeOptions(**values))
