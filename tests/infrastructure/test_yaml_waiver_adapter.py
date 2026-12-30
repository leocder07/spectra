"""Tests for ``YamlWaiverAdapter`` — Ed25519-signed waiver loading.

Covers:
    - missing files → empty tuples
    - signing → re-load → signature verifies → active set contains it
    - unsigned waiver → rejected (logged + dropped, never silently accepted)
    - invalid signature → rejected
    - expired waiver → ``expired`` tuple, NOT ``active``
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from spectra.entities.models import Approver, Waiver
from spectra.infrastructure.yaml_waiver_adapter import (
    YamlWaiverAdapter,
    canonical_waiver_payload,
    generate_keypair,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _build_signed_waiver(
    *,
    finding_signature: str = "f" * 16,
    name: str = "alice",
    expires_in: timedelta = timedelta(days=30),
    repo_signature: str = "a" * 32,
) -> tuple[Waiver, Approver]:
    """Mint an Approver + sign a Waiver — returns the pair ready for the adapter."""
    private_hex, public_hex = generate_keypair()
    waiver = Waiver(
        repo_signature=repo_signature,
        finding_signature=finding_signature,
        reason="documented-bypass approved",
        waived_by=name,
        waived_at=_now(),
        expires_at=_now() + expires_in,
    )
    sig = YamlWaiverAdapter().sign_waiver(waiver, private_hex)
    signed = waiver.model_copy(update={"signature": sig})
    approver = Approver(name=name, email=f"{name}@x.com", public_key=public_hex)
    return signed, approver


def _write_waivers_yaml(path: Path, waivers: list[Waiver]) -> None:
    """Serialize waivers to YAML at ``path`` in the schema the adapter expects."""
    data = {
        "version": 1,
        "waivers": [
            {
                "repo_signature": w.repo_signature,
                "finding_signature": w.finding_signature,
                "reason": w.reason,
                "waived_by": w.waived_by,
                "waived_at": w.waived_at.isoformat(),
                "expires_at": w.expires_at.isoformat(),
                "signature": w.signature,
            }
            for w in waivers
        ],
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _write_approvers_yaml(path: Path, approvers: list[Approver]) -> None:
    data = {
        "version": 1,
        "approvers": [{"name": a.name, "email": a.email, "public_key": a.public_key} for a in approvers],
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


class TestLoadEmpty:
    def test_missing_files_return_empty_tuples(self, tmp_path: Path) -> None:
        adapter = YamlWaiverAdapter()
        active, expired = adapter.load(
            tmp_path / "absent.yml",
            tmp_path / "absent-approvers.yml",
        )
        assert active == ()
        assert expired == ()

    def test_missing_approvers_drops_all_waivers(self, tmp_path: Path) -> None:
        # No approvers file means no public keys to verify against.
        signed, _ = _build_signed_waiver()
        wpath = tmp_path / "waivers.yml"
        _write_waivers_yaml(wpath, [signed])
        adapter = YamlWaiverAdapter()
        active, expired = adapter.load(wpath, tmp_path / "no-approvers.yml")
        assert active == ()
        assert expired == ()


class TestSignAndLoadRoundTrip:
    def test_signed_waiver_loads_and_verifies(self, tmp_path: Path) -> None:
        signed, approver = _build_signed_waiver()
        wpath = tmp_path / "waivers.yml"
        apath = tmp_path / "approvers.yml"
        _write_waivers_yaml(wpath, [signed])
        _write_approvers_yaml(apath, [approver])
        adapter = YamlWaiverAdapter()
        active, expired = adapter.load(wpath, apath)
        assert len(active) == 1
        assert active[0].finding_signature == signed.finding_signature
        assert expired == ()


class TestSignatureRejection:
    def test_unsigned_waiver_rejected(self, tmp_path: Path) -> None:
        signed, approver = _build_signed_waiver()
        unsigned = signed.model_copy(update={"signature": ""})
        wpath = tmp_path / "waivers.yml"
        apath = tmp_path / "approvers.yml"
        _write_waivers_yaml(wpath, [unsigned])
        _write_approvers_yaml(apath, [approver])
        adapter = YamlWaiverAdapter()
        active, expired = adapter.load(wpath, apath)
        assert active == ()
        assert expired == ()

    def test_corrupted_signature_rejected(self, tmp_path: Path) -> None:
        signed, approver = _build_signed_waiver()
        # Flip a hex char in the signature to invalidate it
        broken_sig = ("0" if signed.signature[0] != "0" else "1") + signed.signature[1:]
        broken = signed.model_copy(update={"signature": broken_sig})
        wpath = tmp_path / "waivers.yml"
        apath = tmp_path / "approvers.yml"
        _write_waivers_yaml(wpath, [broken])
        _write_approvers_yaml(apath, [approver])
        adapter = YamlWaiverAdapter()
        active, _ = adapter.load(wpath, apath)
        assert active == ()

    def test_signature_from_unknown_approver_rejected(self, tmp_path: Path) -> None:
        signed_alice, _ = _build_signed_waiver(name="alice")
        # Approvers file lists bob — alice is unknown
        _, bob = _build_signed_waiver(name="bob")
        wpath = tmp_path / "waivers.yml"
        apath = tmp_path / "approvers.yml"
        _write_waivers_yaml(wpath, [signed_alice])
        _write_approvers_yaml(apath, [bob])
        adapter = YamlWaiverAdapter()
        active, _ = adapter.load(wpath, apath)
        assert active == ()


class TestExpiredWaivers:
    def test_expired_waiver_goes_to_expired_tuple(self, tmp_path: Path) -> None:
        signed, approver = _build_signed_waiver(
            expires_in=timedelta(days=-1),  # already expired
        )
        wpath = tmp_path / "waivers.yml"
        apath = tmp_path / "approvers.yml"
        _write_waivers_yaml(wpath, [signed])
        _write_approvers_yaml(apath, [approver])
        adapter = YamlWaiverAdapter()
        active, expired = adapter.load(wpath, apath)
        assert active == ()
        assert len(expired) == 1


class TestCanonicalPayload:
    def test_payload_excludes_signature_field(self) -> None:
        signed, _ = _build_signed_waiver()
        payload = canonical_waiver_payload(signed)
        # The signature value must NOT appear in the canonical payload —
        # otherwise we couldn't sign it without circular-dep.
        assert signed.signature not in payload.decode("utf-8")
        # The dict key 'signature' (with quote) must not be present
        assert b'"signature":' not in payload
        # Still includes the substantive fields
        assert signed.finding_signature in payload.decode("utf-8")

    def test_payload_is_deterministic(self) -> None:
        signed, _ = _build_signed_waiver()
        p1 = canonical_waiver_payload(signed)
        p2 = canonical_waiver_payload(signed)
        assert p1 == p2


class TestTrustedApproversFile:
    """A pull request must not be able to approve its own waivers."""

    def _checkout(self, root: Path) -> str:
        from spectra.infrastructure.yaml_waiver_adapter import generate_keypair

        private_hex, public_hex = generate_keypair()
        now = datetime.now(UTC)
        waiver = Waiver(
            repo_signature="a" * 32,
            finding_signature="f" * 16,
            reason="self approved",
            waived_by="mallory",
            waived_at=now,
            expires_at=now + timedelta(days=1),
            signature="",
        )
        signature = YamlWaiverAdapter().sign_waiver(waiver, private_hex)
        entry = {**waiver.model_dump(mode="json"), "signature": signature}
        approver = {"name": "mallory", "email": "m@example.com", "public_key": public_hex}
        (root / ".spectra-waivers.yml").write_text(yaml.safe_dump({"version": 1, "waivers": [entry]}))
        roster = yaml.safe_dump({"version": 1, "approvers": [approver]})
        (root / ".spectra-approvers.yml").write_text(roster)
        return roster

    def test_checkout_roster_is_ignored_when_a_trusted_file_is_set(self, tmp_path, monkeypatch) -> None:
        from spectra.infrastructure.main import _load_waivers

        repo = tmp_path / "repo"
        repo.mkdir()
        roster = self._checkout(repo)
        monkeypatch.delenv("SPECTRA_APPROVERS_FILE", raising=False)
        assert len(_load_waivers(str(repo))[0]) == 1
        trusted = tmp_path / "trusted.yml"
        trusted.write_text("version: 1\napprovers: []\n")
        monkeypatch.setenv("SPECTRA_APPROVERS_FILE", str(trusted))
        assert _load_waivers(str(repo)) == ((), ())
        trusted.write_text(roster)
        assert len(_load_waivers(str(repo))[0]) == 1

    def test_missing_trusted_file_applies_no_waivers(self, tmp_path, monkeypatch, caplog) -> None:
        from spectra.infrastructure.main import _load_waivers

        self._checkout(tmp_path)
        monkeypatch.setenv("SPECTRA_APPROVERS_FILE", str(tmp_path / "gone.yml"))
        assert _load_waivers(str(tmp_path)) == ((), ())
        assert "SPECTRA_APPROVERS_FILE" in caplog.text
