"""Outbound webhook notifier adapters — Layer 4 (#27 + #34).

Two adapters that satisfy ``NotifierPort``:

- :class:`SlackWebhookAdapter` — POSTs Slack Block Kit JSON to an
  incoming webhook URL (``hooks.slack.com``).
- :class:`TeamsWebhookAdapter` — POSTs Microsoft Teams Adaptive Card
  JSON to an Office connector webhook URL (``webhook.office.com``).

Both adapters share a contract: webhook outages MUST never abort the
analysis pipeline. Transport errors and 5xx responses are logged at
DEBUG and swallowed. Programmer errors at construction time (malformed
URL, wrong host) raise ``ValueError`` so misconfiguration fails fast.

Why no new dep: Spectra already ships ``httpx`` (see ``pyproject.toml``)
for the Anthropic adapter; we reuse the same client class so the
runtime install stays exactly the same size as before #27 + #34.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

import httpx

from spectra.entities.enums import Severity

if TYPE_CHECKING:
    from spectra.entities.models import NotifierMessage
    from spectra.use_cases.interfaces import NotifierPort

_LOG = logging.getLogger("spectra.notifiers")

# Conservative timeout — webhook calls are best-effort, not on the
# critical path. Long enough for slow corporate proxies, short enough
# that a hung endpoint cannot stall the pipeline.
_DEFAULT_TIMEOUT_SECONDS: Final[float] = 5.0

# Maps severity → Slack attachment color (hex). Defaults track the
# Spectra brand palette (see CLAUDE.md §Brand Voice).
_SEVERITY_COLOR: Final[dict[Severity, str]] = {
    "critical": "#EF4444",  # red
    "high": "#F59E0B",  # amber
    "medium": "#F59E0B",  # amber
    "low": "#7C3AED",  # violet
    "info": "#22C55E",  # green
}

# Slack-friendly emoji prefixes by severity — used in the section header.
_SEVERITY_EMOJI: Final[dict[Severity, str]] = {
    "critical": ":rotating_light:",
    "high": ":warning:",
    "medium": ":warning:",
    "low": ":information_source:",
    "info": ":white_check_mark:",
}

_SLACK_HOST_SUFFIX: Final[str] = "hooks.slack.com"
_TEAMS_HOST: Final[re.Pattern[str]] = re.compile(r"(?:[a-z0-9-]+\.)*webhook\.office(?:365)?\.(?:com|us)")


def _is_slack_host(host: str) -> bool:
    return host == _SLACK_HOST_SUFFIX or host.endswith(f".{_SLACK_HOST_SUFFIX}")


def _is_teams_host(host: str) -> bool:
    return _TEAMS_HOST.fullmatch(host) is not None


def _require_https(webhook_url: str) -> None:
    """Refuse plain HTTP: the URL itself is the credential."""
    if urlparse(webhook_url).scheme != "https":
        msg = "Webhook URL must start with https://"
        raise ValueError(msg)


def _escape_slack(text: str) -> str:
    """Escape Slack control characters, so a finding title cannot ping a channel."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _is_webhook_host(host: str) -> bool:
    """Return True for a Slack or Teams incoming-webhook host."""
    return _is_slack_host(host) or _is_teams_host(host)


def _redact_webhook_url(value: object) -> object:
    """Drop the path of a webhook URL; return anything else unchanged."""
    if isinstance(value, httpx.URL) and _is_webhook_host(value.host.lower()):
        return f"{value.scheme}://{value.host}/[redacted]"
    return value


class _WebhookUrlFilter(logging.Filter):
    """Keep webhook URLs out of httpx's own request log.

    A webhook URL is a credential: anyone who has it can post. httpx logs
    every request URL at INFO, which ``analyze --verbose`` prints.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact webhook URLs in the record's arguments; never drop it."""
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_webhook_url(arg) for arg in record.args)
        return True


logging.getLogger("httpx").addFilter(_WebhookUrlFilter())


class SlackWebhookAdapter:
    """``NotifierPort`` implementation for Slack incoming webhooks (#27).

    Constructor validates the URL host so a wrong webhook (e.g. a Teams
    URL pasted by mistake) fails fast rather than silently 404-ing.
    """

    def __init__(
        self,
        webhook_url: str,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Wire the webhook target. Raises ValueError on a non-Slack URL.

        Args:
            webhook_url: ``https://hooks.slack.com/services/...`` URL.
            timeout_seconds: Per-request timeout. Defaults to 5s.
            transport: Optional ``httpx.AsyncBaseTransport`` used by
                tests to capture requests without real network I/O.
        """
        host = (urlparse(webhook_url).hostname or "").lower()
        if not _is_slack_host(host):
            msg = f"Not a Slack webhook URL (expected hooks.slack.com host), got host {host!r}"
            raise ValueError(msg)
        _require_https(webhook_url)
        self._webhook_url = webhook_url
        self._timeout = timeout_seconds
        self._transport = transport

    async def send(self, message: NotifierMessage) -> bool:
        """POST a Block Kit payload to Slack; never raises on outage."""
        payload = _render_slack_payload(message)
        return await _post_json_safe(
            url=self._webhook_url,
            payload=payload,
            timeout=self._timeout,
            transport=self._transport,
            channel_label="slack",
        )


class TeamsWebhookAdapter:
    """``NotifierPort`` implementation for Microsoft Teams Office connectors (#34)."""

    def __init__(
        self,
        webhook_url: str,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Wire the webhook target. Raises ValueError on a non-Teams URL."""
        host = (urlparse(webhook_url).hostname or "").lower()
        if not _is_teams_host(host):
            msg = f"Not a Teams webhook URL (expected webhook.office.com host), got host {host!r}"
            raise ValueError(msg)
        _require_https(webhook_url)
        self._webhook_url = webhook_url
        self._timeout = timeout_seconds
        self._transport = transport

    async def send(self, message: NotifierMessage) -> bool:
        """POST an Adaptive Card payload to Teams; never raises on outage."""
        payload = _render_teams_payload(message)
        return await _post_json_safe(
            url=self._webhook_url,
            payload=payload,
            timeout=self._timeout,
            transport=self._transport,
            channel_label="teams",
        )


def notifier_from_url(webhook_url: str) -> NotifierPort:
    """Auto-detect Slack vs Teams from the URL and return the matching adapter.

    Slack URLs include ``hooks.slack.com``; Teams URLs include
    ``webhook.office.com``. Anything else raises ``ValueError`` so a
    typo fails fast at the CLI seam.
    """
    host = (urlparse(webhook_url).hostname or "").lower()
    if _is_slack_host(host):
        return SlackWebhookAdapter(webhook_url=webhook_url)
    if _is_teams_host(host):
        return TeamsWebhookAdapter(webhook_url=webhook_url)
    msg = f"Unrecognized webhook URL host {host!r}: expected Slack (hooks.slack.com) or Teams (webhook.office.com)"
    raise ValueError(msg)


# ── Renderers ────────────────────────────────────────────────


def _render_slack_payload(message: NotifierMessage) -> dict[str, object]:
    """Build the Slack Block Kit JSON payload for ``message``."""
    color = message.color or _SEVERITY_COLOR.get(message.severity, "#7C3AED")
    emoji = _SEVERITY_EMOJI.get(message.severity, "")
    blocks: list[dict[str, object]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"{emoji} {message.title}".strip(),
                "emoji": True,
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _escape_slack(message.body_markdown),
            },
        },
    ]
    if message.link_url:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Open report"},
                        "url": message.link_url,
                    }
                ],
            }
        )
    return {
        "blocks": blocks,
        "attachments": [{"color": color, "blocks": []}],
    }


def _render_teams_payload(message: NotifierMessage) -> dict[str, object]:
    """Build the Microsoft Teams Adaptive Card JSON payload for ``message``."""
    body: list[dict[str, object]] = [
        {
            "type": "TextBlock",
            "size": "Large",
            "weight": "Bolder",
            "text": message.title,
            "wrap": True,
        },
        {
            "type": "TextBlock",
            "text": message.body_markdown,
            "wrap": True,
        },
    ]
    actions: list[dict[str, object]] = []
    if message.link_url:
        actions.append(
            {
                "type": "Action.OpenUrl",
                "title": "Open report",
                "url": message.link_url,
            }
        )
    card: dict[str, object] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
        "actions": actions,
    }
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": card,
            }
        ],
    }


# ── HTTP plumbing ────────────────────────────────────────────


async def _post_json_safe(
    *,
    url: str,
    payload: dict[str, object],
    timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    channel_label: str,
) -> bool:
    """POST ``payload``; True when accepted. Logs + swallows transport errors."""
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            response = await client.post(url, json=payload)
        if not response.is_success:  # a redirect is not a delivery
            _LOG.debug(
                "Notifier %s POST returned %d: %s",
                channel_label,
                response.status_code,
                response.text[:200],
            )
            return False
    except (httpx.TransportError, httpx.HTTPError, OSError) as exc:
        _LOG.debug("Notifier %s POST failed: %s", channel_label, exc)
        return False
    return True


__all__ = [
    "SlackWebhookAdapter",
    "TeamsWebhookAdapter",
    "notifier_from_url",
]
