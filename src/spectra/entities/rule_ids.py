"""Rule names a specialist finding can carry in ``Finding.rule_id``.

The names are an interface: ``forbidden_rule_ids`` in ``.spectra-policy.yml``,
``spectra waive --rule-id`` and ``# spectra: ignore-next-line`` match on them.
Add names freely, but do not rename or remove one without a changelog entry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from spectra.entities.enums import Dimension

SPECIALIST_RULE_IDS: dict[Dimension, tuple[str, ...]] = {
    "architecture": (
        "circular-dependency",
        "layer-violation",
        "god-class",
        "tight-coupling",
        "missing-abstraction",
        "global-state",
        "inconsistent-structure",
    ),
    "security": (
        "hardcoded-secret",
        "sql-injection",
        "command-injection",
        "code-injection",
        "cross-site-scripting",
        "path-traversal",
        "server-side-request-forgery",
        "unsafe-deserialization",
        "missing-authentication",
        "broken-access-control",
        "missing-input-validation",
        "weak-cryptography",
        "insecure-transport",
        "sensitive-data-exposure",
        "insecure-configuration",
        "missing-rate-limit",
    ),
    "quality": (
        "high-complexity",
        "long-function",
        "duplicate-code",
        "dead-code",
        "poor-naming",
        "missing-tests",
        "poor-error-handling",
        "weak-typing",
        "logic-error",
    ),
    "documentation": (
        "missing-readme-section",
        "missing-api-docs",
        "missing-docstring",
        "outdated-docs",
        "missing-examples",
        "missing-changelog",
        "missing-decision-record",
    ),
    "maintainability": (
        "vulnerable-dependency",
        "outdated-dependency",
        "unmaintained-dependency",
        "unpinned-dependency",
        "missing-lockfile",
        "unused-dependency",
        "license-conflict",
        "missing-update-automation",
    ),
    "performance": (
        "n-plus-one-query",
        "unbounded-growth",
        "memory-leak",
        "missing-cache",
        "blocking-io",
        "inefficient-algorithm",
        "missing-pagination",
        "missing-timeout",
        "sequential-io",
    ),
}


def specialist_rule_id(dimension: Dimension, value: object) -> str:
    """Return ``value`` when it is a known name for ``dimension``, else ``""``.

    An agent can invent a name, or be talked into the prompt-injection one.
    Neither may reach a policy, a waiver or an ignore comment.
    """
    name = value.strip().lower() if isinstance(value, str) else ""
    return name if name in SPECIALIST_RULE_IDS.get(dimension, ()) else ""


__all__ = ["SPECIALIST_RULE_IDS", "specialist_rule_id"]
