"""Everything ``spectra analyze`` asks of one run, as a single value.

The CLI builds it and the composition root reads it. A new option is a
field here, a Typer parameter in ``cli_controller.analyze``, and a use in
``infrastructure.main``.
"""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass, field

DEFAULT_TEAM = "default"


@dataclass(frozen=True)
class AnalyzeOptions:
    """The options of one ``analyze`` run.

    Fields that can hold a URL with a password or token in it are left out
    of the ``repr``, so logging the options does not print a secret.
    """

    repo_url: str = field(repr=False)
    """Git HTTPS URL or local path to analyze."""
    output_path: str
    """Where the rendered report is written."""
    _: KW_ONLY
    skip_critique: bool = False
    output_format: str = "html"
    """``html``, ``json`` or ``sarif``."""
    force: bool = False
    """Skip cache reads, but still write the cache."""
    no_cache: bool = False
    """Neither read nor write the cache."""
    agent_overrides: dict[str, object] | None = None
    """Model and effort per agent role."""
    honor_gitignore: bool = True
    allow_secrets: bool = False
    """Continue when the pre-flight scan finds a secret (SPEC-011)."""
    audit_sink: str | None = field(default=None, repr=False)
    """``stdout``, ``file:<path>`` or ``otlp:<url>``."""
    classification: str = "confidential"
    """``confidential``, or ``public`` for a redacted report."""
    max_cost_usd: float | None = None
    max_cost_per_hour: float | None = None
    cache_remote: str | None = field(default=None, repr=False)
    """``redis://`` URL of the shared cache; unset falls back to ``SPECTRA_CACHE_REDIS``."""
    otel_endpoint: str | None = field(default=None, repr=False)
    """OTLP/HTTP endpoint for traces; unset turns tracing off."""
    team: str = DEFAULT_TEAM
    """Team tag on every span, for cost attribution."""
    rate_limit_rpm: int | None = None
    """Requests per minute; unset turns rate coordination off."""
    rate_coordinator_url: str | None = field(default=None, repr=False)
    """``inmemory`` or a ``redis://`` URL; ignored without ``rate_limit_rpm``."""
    notify_webhook: str | None = field(default=None, repr=False)
    """Slack or Teams webhook for drift and critical-finding alerts."""
    no_drift_alert: bool = False
    """Send no drift alert; critical findings are still sent."""
    memory_dir: str | None = None
    no_memory: bool = False
    check_deps: bool = False
    """Look up locked dependency versions in OSV.dev; off because it sends package names out."""
    check_deps_exclude: tuple[str, ...] = ()
    """Package-name globs that are never sent to OSV.dev."""


__all__ = ["DEFAULT_TEAM", "AnalyzeOptions"]
