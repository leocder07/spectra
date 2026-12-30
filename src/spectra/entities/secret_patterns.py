"""Credential shapes shared by the pre-flight scan and by report redaction.

Layer 1: compiled patterns and one pure function, no I/O.

``SECRET_PATTERNS`` is precise, because a hit stops a run. Redaction may be
wider, because a hit only hides text, so ``redact_secrets`` adds more shapes.
"""

from __future__ import annotations

import re
from typing import Final

REDACTED: Final[str] = "[redacted]"

SECRET_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    # AWS access key, long-lived (AKIA) or temporary (ASIA): 4 prefix + 16.
    ("aws_access_key", re.compile(r"\bA(?:KI|SI)A[0-9A-Z]{16}\b")),
    # GitHub tokens: classic, OAuth, app and refresh (gh?_), fine-grained PAT.
    (
        "github_pat",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    ),
    # Anthropic API key — sk-ant-* with at least 32 chars of payload.
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{32,}\b")),
    # OpenAI API key: project, service-account and admin keys.
    ("openai_key", re.compile(r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{32,}")),
    # Bearer token — capital "Bearer " required to avoid false hits.
    ("bearer_token", re.compile(r"\bBearer [A-Za-z0-9._-]{20,}\b")),
    # Slack incoming webhook — URL prefix uniquely identifies it.
    (
        "slack_webhook",
        re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+"),
    ),
    # Private key headers: PKCS#8 (plain or ENCRYPTED), RSA/EC/DSA/OPENSSH, PGP.
    (
        "private_key",
        re.compile(r"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----"),
    ),
)

# Quantifiers are bounded: the text comes from a repository we do not trust.
_PRIVATE_KEY_BLOCK: Final[re.Pattern[str]] = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY.*?(?:-----END [A-Z0-9 ]{0,40}-----|\Z)", re.DOTALL
)
_VENDOR_TOKEN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|xox[a-z]-[A-Za-z0-9-]{10,}|glpat-[A-Za-z0-9_-]{16,}"
    r"|Basic [A-Za-z0-9+/]{20,}={0,2}|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,}|AIza[A-Za-z0-9_-]{30,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?)"
)
_URL_PASSWORD: Final[re.Pattern[str]] = re.compile(r"(://[^\s/:@]{0,100}:)(?!\$)[^\s/@]{1,200}(?=@)")
# ``password: value`` and ``API_KEY=value``; ``${{ secrets.X }}`` and ``$VAR`` stay.
_NAMED_VALUE: Final[re.Pattern[str]] = re.compile(
    r"((?:api[_-]?key|access[_-]?key|token|secret|passw(?:or)?d|credential)[\w-]{0,40}[\"']?\s{0,5}[:=]\s{0,5}[\"']?)"
    r"(?!\$|\[redacted\])[^\s\"',;]{8,}",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    """Return ``text`` with anything shaped like a credential replaced.

    Call it before shortening ``text``: a key cut in half no longer matches.
    """
    out = _PRIVATE_KEY_BLOCK.sub(REDACTED, text)
    for _name, pattern in SECRET_PATTERNS:
        out = pattern.sub(REDACTED, out)
    out = _VENDOR_TOKEN.sub(REDACTED, out)
    out = _URL_PASSWORD.sub(rf"\1{REDACTED}", out)
    return _NAMED_VALUE.sub(rf"\1{REDACTED}", out)


__all__ = ["REDACTED", "SECRET_PATTERNS", "redact_secrets"]
