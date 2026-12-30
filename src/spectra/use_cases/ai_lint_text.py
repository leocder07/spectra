"""Text helpers for ``spectra ai-lint``: hidden-Unicode detection and output sanitising.

Layer 2 — pure functions, no I/O.

Everything the scanner reports comes from a repository the attacker may
control, so every string that reaches a terminal, a SARIF file or a PR
comment passes through :func:`sanitize_untrusted` first. It redacts
anything shaped like a credential, because ai-lint also reads files that
the pre-flight secret scan was told to skip. It then renders
invisible and control characters as ``<U+XXXX>`` and neutralises GitHub
Actions workflow commands: a leading ``::`` and a legacy ``##[`` anywhere.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from spectra.entities.secret_patterns import redact_secrets

_EVIDENCE_LIMIT = 160
_ESCAPED_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs", "Zl", "Zp"})

# Invisible characters with no legitimate use in agent instructions or
# workflow YAML. ZWJ/ZWNJ (emoji, Indic and Persian text) and LRM/RLM
# (right-to-left prose) are deliberately absent: they are common and benign.
_HIDDEN_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x200B, 0x200B, "zero-width space"),
    (0x202A, 0x202E, "bidi override"),
    (0x2060, 0x2064, "invisible operator"),
    (0x2066, 0x2069, "bidi isolate"),
    (0x180E, 0x180E, "mongolian vowel separator"),
    (0xE0000, 0xE007F, "unicode tag"),
    (0xE0100, 0xE01EF, "variation selector supplement"),
)
# A subdivision flag (e.g. Scotland) is U+1F3F4, 2-6 tag letters or digits,
# then CANCEL TAG U+E007F. Only that exact shape is exempt from detection.
_FLAG_SEQUENCE = re.compile("\U0001f3f4[\U000e0030-\U000e0039\U000e0061-\U000e007a]{2,6}\U000e007f")


@dataclass(frozen=True)
class HiddenCharHit:
    """First hidden character found in a text, plus the total count."""

    line: int
    codepoint: int
    label: str
    count: int


def sanitize_untrusted(text: str, limit: int = _EVIDENCE_LIMIT) -> str:
    """Return ``text`` safe to print anywhere: secrets redacted, escaped, single-line, truncated."""
    out = [_escape_char(ch) for ch in redact_secrets(text)]
    cleaned = "".join(out).strip().replace("##[", "# #[")
    if cleaned.startswith("::"):
        cleaned = ": :" + cleaned[2:]
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1] + "…"
    return cleaned


def _escape_char(ch: str) -> str:
    if ch in "\n\r\t":
        return " "
    if _hidden_label(ord(ch)) or unicodedata.category(ch) in _ESCAPED_CATEGORIES:
        return f"<U+{ord(ch):04X}>"
    return ch


def _hidden_label(codepoint: int) -> str:
    for low, high, label in _HIDDEN_RANGES:
        if low <= codepoint <= high:
            return label
    return ""


def find_hidden_chars(text: str) -> HiddenCharHit | None:
    """Locate invisible characters that can smuggle instructions to an agent.

    A BOM at offset 0 and tag characters inside a subdivision-flag emoji
    sequence are ignored. Returns ``None`` when the text is clean.
    """
    exempt = {i for m in _FLAG_SEQUENCE.finditer(text) for i in range(m.start(), m.end())}
    first: tuple[int, int, str] | None = None
    count = 0
    for index, ch in enumerate(text):
        codepoint = ord(ch)
        label = "" if index in exempt else _classify_hidden(codepoint, index)
        if label:
            count += 1
            first = first or (index, codepoint, label)
    if first is None:
        return None
    line = text.count("\n", 0, first[0]) + 1
    return HiddenCharHit(line=line, codepoint=first[1], label=first[2], count=count)


def _classify_hidden(codepoint: int, index: int) -> str:
    if codepoint == 0xFEFF:
        return "" if index == 0 else "zero-width no-break space"
    return _hidden_label(codepoint)


__all__ = ["HiddenCharHit", "find_hidden_chars", "sanitize_untrusted"]
