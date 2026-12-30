"""Signatures made with cryptography 44.0.3 must keep verifying after upgrades.

The constants below were generated once with cryptography 44.0.3 and throwaway
keys whose private halves were discarded. Do not regenerate them: a failure
here means receipts and waivers that users already hold would stop verifying.
"""

from __future__ import annotations

from datetime import UTC, datetime

from spectra.entities.models import Approver, Waiver
from spectra.entities.receipt import ScanReceipt
from spectra.infrastructure.receipt_signer import verify_receipt
from spectra.infrastructure.yaml_waiver_adapter import YamlWaiverAdapter

_RECEIPT_PUBLIC_KEY = b"""\
-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAIu6dHr0nc6y9mjP8dRO8gD/ozcCeaVDZK0klQhgd7jA=
-----END PUBLIC KEY-----
"""

_RECEIPT = ScanReceipt(
    scan_id="00000000000000000000000000000001",
    repo_signature="fe8716ff70593e1c02ec34814f90bd80",
    score_card_hash="b17c9e687998043272583af1316cdc8b7792ab205af47d80da2e9b3e687037f7",
    timestamp=datetime(2026, 12, 30, tzinfo=UTC),
    spectra_version="0.0.0",
    signature=(
        "0447d354eaf60f2c26676e42d30857c4f399cf2877acb502499016732d6104f2"
        "bce1af5e983ead21825046f73838d961c87e4fa3ccb85596d2d55aee15cf5302"
    ),
    public_key_fingerprint="d070479e05df9a9a",
)

_WAIVER = Waiver(
    repo_signature="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    finding_signature="ffffffffffffffff",
    reason="accepted risk",
    waived_by="alice",
    waived_at=datetime(2026, 12, 30, tzinfo=UTC),
    expires_at=datetime(2027, 3, 30, tzinfo=UTC),
    signature=(
        "f241739fb89125d41151e4de94431cfbad4f8783b64e725e0058f4c37712f328"
        "a41ae2d87470f65c6f9b92e5392a56edb555c6b7168bee55b136545e837aca07"
    ),
)

_APPROVER = Approver(
    name="alice",
    email="alice@example.com",
    public_key="c36a554832899b5b52bba249cb1eab7679698cad07e9a77aa1748008f65ce7b5",
)

# An EC key on sect163k1, a curve cryptography 47 removed.
_REMOVED_CURVE_PUBLIC_KEY = b"""\
-----BEGIN PUBLIC KEY-----
MEAwEAYHKoZIzj0CAQYFK4EEAAEDLAAEBx2/CGx2D7uCIAYT4I65DSqHnWL/BEI2
Z0DjC0wAK6eiimgSgs8LAsjs
-----END PUBLIC KEY-----
"""


class TestSignaturesFromCryptography44:
    def test_receipt_still_verifies(self) -> None:
        assert verify_receipt(_RECEIPT, _RECEIPT_PUBLIC_KEY)

    def test_altered_receipt_is_rejected(self) -> None:
        altered = _RECEIPT.model_copy(update={"score_card_hash": "0" * 64})
        assert not verify_receipt(altered, _RECEIPT_PUBLIC_KEY)

    def test_waiver_still_verifies(self) -> None:
        assert YamlWaiverAdapter().verify(_WAIVER, (_APPROVER,))

    def test_altered_waiver_is_rejected(self) -> None:
        altered = _WAIVER.model_copy(update={"finding_signature": "e" * 16})
        assert not YamlWaiverAdapter().verify(altered, (_APPROVER,))


class TestUnsupportedPublicKey:
    def test_removed_curve_is_rejected_without_crashing(self) -> None:
        """cryptography 47+ raises UnsupportedAlgorithm here, not ValueError."""
        assert not verify_receipt(_RECEIPT, _REMOVED_CURVE_PUBLIC_KEY)
