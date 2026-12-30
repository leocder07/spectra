"""Redaction of credential-shaped text. Fake keys are built at run time."""

from __future__ import annotations

import pytest

from spectra.entities.secret_patterns import redact_secrets
from spectra.use_cases.ai_lint_text import sanitize_untrusted

_FILL = "a1B2c3D4" * 5
_KEY_BLOCK = "-----BEGIN {0}PRIVATE KEY-----\n" + _FILL + "\n-----END {0}PRIVATE KEY-----"


@pytest.mark.parametrize(
    "secret",
    [
        "AKIA" + "ABCD1234" * 2,
        "ghp_" + _FILL,
        "github_pat_" + _FILL,
        "sk-ant-" + _FILL,
        "sk-" + _FILL,
        "xoxb-" + _FILL,
        "glpat-" + _FILL,
        "npm_" + _FILL,
        "eyJ" + _FILL + "." + _FILL + "." + _FILL,
        "Bearer " + _FILL,
        "Basic " + _FILL,
        "https://hooks.slack.com/services/" + _FILL,
        _KEY_BLOCK.format(""),
        _KEY_BLOCK.format("RSA "),
    ],
)
def test_known_shapes_are_redacted(secret: str) -> None:
    assert redact_secrets(f"before {secret} after") == "before [redacted] after"


def test_cut_off_private_key_is_redacted_to_the_end() -> None:
    assert redact_secrets("x -----BEGIN PRIVATE KEY-----\n" + _FILL) == "x [redacted]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password: hunter2hunter2 ok", "password: [redacted] ok"),
        ("API_KEY='correct-horse'", "API_KEY='[redacted]'"),
        ('"client_secret": "correct-horse"', '"client_secret": "[redacted]"'),
        ("https://bob:pw@example.com/x", "https://bob:[redacted]@example.com/x"),
    ],
)
def test_named_values_are_redacted(text: str, expected: str) -> None:
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "github_token: ${{ secrets.GITHUB_TOKEN }}",
        "TOKEN=$GITHUB_TOKEN gh pr view",
        "Review this: ${{ github.event.issue.body }}",
        "on: issue_comment, pull_request_review",
        "uses: anthropics/claude-code-action@v1",
        "https://example.com:8080/path",
    ],
)
def test_ordinary_evidence_is_unchanged(text: str) -> None:
    assert redact_secrets(text) == text


def test_key_across_the_cut_is_redacted_before_shortening() -> None:
    secret = "ghp_" + _FILL
    shown = sanitize_untrusted("x" * 149 + " " + secret)
    assert "ghp_" not in shown
    assert len(shown) <= 160
