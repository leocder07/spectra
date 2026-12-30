"""Waiver signing — the byte payload both signing and verification agree on (#18).

Layer 2. The CLI signs through the injected ``SignerPort`` and
``YamlWaiverAdapter`` verifies, so the payload lives here where both can
import it without the CLI reaching into infrastructure.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from spectra.entities.models import Waiver
    from spectra.use_cases.interfaces import SignerPort


def canonical_waiver_payload(waiver: Waiver) -> bytes:
    """Return the deterministic byte payload that gets signed.

    Excludes the ``signature`` field (it cannot reference itself) and
    serialises the remaining fields as sorted-key JSON. Datetimes are
    rendered as ISO-8601 with explicit UTC offset so cross-platform
    re-encoding round-trips bit-for-bit.

    Args:
        waiver: The waiver to canonicalize.

    Returns:
        UTF-8 encoded bytes ready for Ed25519 signing or verification.
    """
    payload = {
        "repo_signature": waiver.repo_signature,
        "finding_signature": waiver.finding_signature,
        "reason": waiver.reason,
        "waived_by": waiver.waived_by,
        "waived_at": waiver.waived_at.isoformat(),
        "expires_at": waiver.expires_at.isoformat(),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_waiver(waiver: Waiver, private_hex: str, signer: SignerPort) -> Waiver:
    """Return a copy of ``waiver`` carrying its hex signature.

    Raises:
        ValueError: when ``private_hex`` is not a 64-char hex key.
    """
    signature = signer.sign(canonical_waiver_payload(waiver), private_hex)
    return waiver.model_copy(update={"signature": signature.hex()})


__all__ = ["canonical_waiver_payload", "sign_waiver"]
