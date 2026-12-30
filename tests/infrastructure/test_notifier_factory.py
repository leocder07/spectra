"""Tests for the notifier factory — auto-detects Slack vs Teams from URL host."""

from __future__ import annotations

import logging

import httpx
import pytest

from spectra.entities.models import NotifierMessage
from spectra.infrastructure.notifiers import (
    SlackWebhookAdapter,
    TeamsWebhookAdapter,
    notifier_from_url,
)


def test_slack_url_routes_to_slack_adapter() -> None:
    adapter = notifier_from_url("https://hooks.slack.com/services/T0/B0/SECRET")
    assert isinstance(adapter, SlackWebhookAdapter)


def test_teams_url_routes_to_teams_adapter() -> None:
    adapter = notifier_from_url("https://outlook.webhook.office.com/webhookb2/abc")
    assert isinstance(adapter, TeamsWebhookAdapter)


def test_unknown_url_raises() -> None:
    with pytest.raises(ValueError, match=r"Slack|Teams"):
        notifier_from_url("https://example.com/wat")


_SLACK_URL = "https://hooks.slack.com/services/T0/B0/SECRET"
_TEAMS_URL = "https://acme.webhook.office.com/webhookb2/SECRET"


@pytest.mark.asyncio
@pytest.mark.parametrize(("adapter_cls", "url"), [(SlackWebhookAdapter, _SLACK_URL), (TeamsWebhookAdapter, _TEAMS_URL)])
@pytest.mark.parametrize("status", [200, 500])
async def test_debug_logs_never_contain_webhook_url(
    adapter_cls: type[SlackWebhookAdapter] | type[TeamsWebhookAdapter],
    url: str,
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """httpx logs request URLs at INFO; the webhook path must be redacted."""
    transport = httpx.MockTransport(lambda _request: httpx.Response(status))
    with caplog.at_level(logging.DEBUG):
        await adapter_cls(url, transport=transport).send(NotifierMessage(title="t", body_markdown="b", severity="info"))
    assert "HTTP Request: POST" in caplog.text
    assert "[redacted]" in caplog.text
    assert "SECRET" not in caplog.text


@pytest.mark.asyncio
async def test_other_httpx_request_logs_are_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    """The filter only touches webhook hosts."""
    transport = httpx.MockTransport(lambda _request: httpx.Response(200))
    with caplog.at_level(logging.INFO):
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://example.com/path")
    assert "https://example.com/path" in caplog.text


@pytest.mark.parametrize("adapter_cls", [SlackWebhookAdapter, TeamsWebhookAdapter])
def test_constructor_error_leaves_out_full_url(
    adapter_cls: type[SlackWebhookAdapter] | type[TeamsWebhookAdapter],
) -> None:
    with pytest.raises(ValueError, match=r"example\.com") as excinfo:
        adapter_cls("https://example.com/hook/SECRET")
    assert "SECRET" not in str(excinfo.value)
