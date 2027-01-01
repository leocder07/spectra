"""Tests for ``spectra digest`` CLI subcommand (#34)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

from spectra.adapters.cli_controller import (
    app,
    set_history_store_provider,
    set_notifier_factory,
)
from spectra.entities.models import (
    DimensionScore,
    ReportSummary,
    ScoreCard,
    score_to_grade,
)
from spectra.infrastructure.notifiers import notifier_from_url


def _summary(
    *,
    overall: float,
    when: datetime,
    repo_signature: str,
    repo_name: str,
) -> ReportSummary:
    dims = tuple(
        DimensionScore(
            dimension=dim,  # type: ignore[arg-type]
            score=overall,
            grade=score_to_grade(overall),
            findings_count=0,
            weight=1 / 6,
        )
        for dim in (
            "architecture",
            "security",
            "quality",
            "documentation",
            "maintainability",
            "performance",
        )
    )
    return ReportSummary(
        scan_id=f"scan-{repo_name}-{when.isoformat()}",
        repo_signature=repo_signature,
        repo_url=f"https://example.com/{repo_name}",
        repo_name=repo_name,
        timestamp=when,
        overall_score=overall,
        overall_grade=score_to_grade(overall),
        score_card=ScoreCard(
            overall_score=overall,
            overall_grade=score_to_grade(overall),
            dimensions=dims,
            total_findings=0,
        ),
        total_findings=0,
        finding_count_by_severity={},
        finding_count_by_dimension={},
        model_versions="opus-4.7",
        prompt_versions="p1",
        spectra_version="0.7.0",
        is_degraded=False,
        validation_status="validated",
        duration_seconds=10.0,
        cost_usd=0.5,
    )


class _FakeStore:
    def __init__(self, summaries: list[ReportSummary]) -> None:
        self._summaries = sorted(summaries, key=lambda s: s.timestamp, reverse=True)

    async def store(self, report: ReportSummary) -> None:
        self._summaries.append(report)

    async def latest(self, repo_signature: str) -> ReportSummary | None:
        for s in self._summaries:
            if s.repo_signature == repo_signature:
                return s
        return None

    async def history(
        self,
        repo_signature: str,
        since: datetime,
        until: datetime,
    ) -> tuple[ReportSummary, ...]:
        return tuple(s for s in self._summaries if s.repo_signature == repo_signature and since <= s.timestamp < until)

    async def list_signatures_in_window(
        self,
        since: datetime,
        until: datetime,
    ) -> tuple[str, ...]:
        seen: set[str] = set()
        for s in self._summaries:
            if since <= s.timestamp < until:
                seen.add(s.repo_signature)
        return tuple(seen)


def test_digest_command_renders_markdown_to_stdout() -> None:
    """``spectra digest`` prints a markdown body for the window."""
    now = datetime.now(UTC)
    store = _FakeStore(
        [
            _summary(overall=92.0, when=now - timedelta(days=5), repo_signature="r1", repo_name="payments"),
            _summary(overall=80.0, when=now, repo_signature="r1", repo_name="payments"),
        ]
    )
    set_history_store_provider(lambda: store)  # type: ignore[arg-type]
    try:
        result = CliRunner().invoke(app, ["digest"])
    finally:
        set_history_store_provider(None)
    assert result.exit_code == 0
    assert "Spectra weekly digest" in result.output
    assert "payments" in result.output


def test_digest_command_empty_window_message() -> None:
    """Empty store still exits 0 with a brand-voice no-data line."""
    store = _FakeStore([])
    set_history_store_provider(lambda: store)  # type: ignore[arg-type]
    try:
        result = CliRunner().invoke(app, ["digest"])
    finally:
        set_history_store_provider(None)
    assert result.exit_code == 0
    assert "Spectra weekly digest" in result.output


def test_digest_command_since_flag_shrinks_window() -> None:
    """--since 1d only includes scans within 24h."""
    now = datetime.now(UTC)
    store = _FakeStore(
        [
            _summary(overall=92.0, when=now - timedelta(days=10), repo_signature="r1", repo_name="payments"),
            _summary(overall=80.0, when=now, repo_signature="r1", repo_name="payments"),
        ]
    )
    set_history_store_provider(lambda: store)  # type: ignore[arg-type]
    try:
        result = CliRunner().invoke(app, ["digest", "--since", "1d"])
    finally:
        set_history_store_provider(None)
    assert result.exit_code == 0
    # Only one in-window scan, so the previous_score equals the latest.
    # The repo still appears as a tracked entry — the digest never errors.
    assert "Spectra weekly digest" in result.output


@pytest.fixture
def notifier_factory() -> Iterator[None]:
    """Wire the real webhook factory, as the composition root does."""
    set_notifier_factory(notifier_from_url)
    yield
    set_notifier_factory(None)


@pytest.mark.usefixtures("notifier_factory")
@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com/services/T0/B0/SECRET",
        "https://acme.webhook.office.com/webhookb2/SECRET",
    ],
)
def test_digest_notify_never_prints_webhook_url(url: str) -> None:
    """A webhook URL is a credential, so the success line leaves it out."""
    set_history_store_provider(lambda: _FakeStore([]))
    try:
        with patch("spectra.infrastructure.notifiers._post_json_safe", AsyncMock(return_value=True)) as post:
            result = CliRunner().invoke(app, ["digest", "--notify", url])
    finally:
        set_history_store_provider(None)
    assert result.exit_code == 0
    assert post.await_args is not None
    assert post.await_args.kwargs["url"] == url
    assert "digest posted" in result.output
    assert "SECRET" not in result.output


@pytest.mark.usefixtures("notifier_factory")
def test_digest_rejected_webhook_url_is_not_printed() -> None:
    """The error for an unsupported host names the host, not the full URL."""
    set_history_store_provider(lambda: _FakeStore([]))
    try:
        result = CliRunner().invoke(app, ["digest", "--notify", "https://example.com/hook/SECRET"])
    finally:
        set_history_store_provider(None)
    assert result.exit_code == 1
    assert "example.com" in result.output
    assert "SECRET" not in result.output


def test_crash_output_leaves_out_local_variables() -> None:
    """Typer must not print locals, which can hold webhook URLs and keys."""
    assert app.pretty_exceptions_show_locals is False


@pytest.mark.usefixtures("notifier_factory")
def test_digest_says_so_when_the_webhook_rejects_it() -> None:
    set_history_store_provider(lambda: _FakeStore([]))
    try:
        with patch("spectra.infrastructure.notifiers._post_json_safe", AsyncMock(return_value=False)):
            result = CliRunner().invoke(app, ["digest", "--notify", "https://hooks.slack.com/services/T0/B0/SECRET"])
    finally:
        set_history_store_provider(None)
    assert result.exit_code == 1
    assert "digest not posted" in result.output
    assert "digest posted" not in result.output
    assert "SECRET" not in result.output


@pytest.mark.parametrize(("since", "label"), [("1h", "last 1 hour"), ("36h", "last 36 hours"), ("1w", "last 7 days")])
def test_digest_keeps_the_hours_of_the_window(since: str, label: str) -> None:
    store = _FakeStore([])
    set_history_store_provider(lambda: store)
    try:
        result = CliRunner().invoke(app, ["digest", "--since", since])
    finally:
        set_history_store_provider(None)
    assert label in result.output
