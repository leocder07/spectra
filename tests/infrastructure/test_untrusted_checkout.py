"""Files in the scanned checkout must not weaken, hang or misdirect a scan."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from spectra.adapters.safe_write import write_output
from spectra.entities.errors import AgentError
from spectra.entities.models import AnalysisReport, Approver, Codebase, DimensionScore, ScoreCard, Waiver
from spectra.infrastructure import main
from spectra.infrastructure.config_reader import read_config_text
from spectra.infrastructure.ed25519_signer import Ed25519SignerAdapter
from spectra.infrastructure.git_adapter import _is_private_ip, _warn_unlisted
from spectra.infrastructure.pathspec_filter_adapter import PathspecFilterAdapter
from spectra.infrastructure.yaml_policy_adapter import YamlPolicyAdapter
from spectra.infrastructure.yaml_waiver_adapter import YamlWaiverAdapter
from spectra.use_cases.waiver_signing import sign_waiver

_ROOT = Path(__file__).resolve().parents[2]


def _report(score: float) -> AnalysisReport:
    dim = DimensionScore(dimension="security", score=score, grade="F", findings_count=0, weight=1.0)
    return AnalysisReport(
        repo_url="https://github.com/test/repo",
        repo_name="repo",
        score_card=ScoreCard(overall_score=score, overall_grade="F", dimensions=(dim,), total_findings=0),
        findings=(),
        analysis_duration_seconds=1.0,
        total_tokens_used=0,
        total_cost_usd=0.0,
        agents_used=("security",),
    )


# ── Report output ────────────────────────────────────────────


def test_report_replaces_a_planted_symlink(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_text("keep me")
    report = tmp_path / "spectra-report.html"
    report.symlink_to(victim)
    write_output(report, "report")
    assert victim.read_text() == "keep me"
    assert (report.read_text(), report.is_symlink()) == ("report", False)


def test_report_does_not_follow_a_linked_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside, checkout = tmp_path / "outside", tmp_path / "checkout"
    outside.mkdir()
    (checkout / "real").mkdir(parents=True)
    (checkout / "artifacts").symlink_to(outside)
    monkeypatch.chdir(checkout)
    for path in ("artifacts/report.json", checkout / "artifacts" / "report.json"):
        with pytest.raises(OSError, match="symlink"):
            write_output(path, "report")
    write_output("real/report.json", "report")
    assert (list(outside.iterdir()), (checkout / "real/report.json").read_text()) == ([], "report")


# ── ADR ingestion ────────────────────────────────────────────


async def test_only_preflight_approved_adrs_reach_memory(tmp_path: Path) -> None:
    adr_dir = tmp_path / "docs/architecture/adr"
    adr_dir.mkdir(parents=True)
    (adr_dir / "ADR-001.md").write_text("# Public decision")
    (adr_dir / "ADR-002.md").write_text("# Ignored decision")
    (adr_dir / "ADR-003.md").write_bytes(b"# \xff\xfe not UTF-8")
    memory = AsyncMock()
    codebase = Codebase(
        repo_url="https://github.com/test/repo",
        repo_name="repo",
        local_path=str(tmp_path),
        file_tree=("docs/architecture/adr/ADR-001.md", "docs/architecture/adr/ADR-003.md"),
    )
    await main._safe_ingest_adrs_at_root(memory_port=memory, codebase=codebase, actor_name="x")
    stored = [call.args[0].payload["adr_path"] for call in memory.append_event.await_args_list]
    assert stored == ["docs/architecture/adr/ADR-001.md"]


# ── Policy and config files ──────────────────────────────────


def test_trusted_policy_wins_over_the_one_in_the_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".spectra-policy.yml").write_text("version: 1\n")
    trusted = tmp_path / "policy.yml"
    trusted.write_text("version: 1\nmin_score_overall: 80\n")
    main._enforce_policy(str(repo), _report(50.0))
    monkeypatch.setenv("SPECTRA_POLICY_FILE", str(trusted))
    with pytest.raises(main.PolicyGateError):
        main._enforce_policy(str(repo), _report(50.0))


def test_missing_trusted_policy_fails_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPECTRA_POLICY_FILE", str(tmp_path / "absent.yml"))
    with pytest.raises(AgentError, match="SPECTRA_POLICY_FILE"):
        main._enforce_policy(str(tmp_path), _report(100.0))


@pytest.mark.parametrize("target", ["/dev/zero", "fifo"])
def test_policy_that_never_ends_is_refused(tmp_path: Path, target: str) -> None:
    if target == "fifo":
        os.mkfifo(tmp_path / "fifo")
    policy = tmp_path / ".spectra-policy.yml"
    policy.symlink_to(target)
    with pytest.raises(AgentError):
        YamlPolicyAdapter().load(policy)


def test_oversized_config_is_refused(tmp_path: Path) -> None:
    big = tmp_path / "big.yml"
    big.write_bytes(b"#" * 1_048_577)
    with pytest.raises(OSError, match="larger"):
        read_config_text(big)


def test_unreadable_ignore_file_stops_the_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".gitignore").write_text("private/\n")

    def refuse(*_args: object, **_kwargs: object) -> str:
        raise PermissionError

    monkeypatch.setattr("spectra.infrastructure.pathspec_filter_adapter.read_config_text", refuse)
    with pytest.raises(AgentError, match=r"\.gitignore"):
        PathspecFilterAdapter().filter_files(str(tmp_path), ["private/a"])


# ── Waivers, addresses, plugin hook ──────────────────────────


def test_approver_cannot_sign_in_another_name() -> None:
    signer = Ed25519SignerAdapter()
    private_key, public_key = signer.generate_keypair()
    _, other_public = signer.generate_keypair()
    approvers = (
        Approver(name="alice", email="a@example.com", public_key=other_public),
        Approver(name="mallory", email="m@example.com", public_key=public_key),
    )
    waiver = Waiver(
        repo_signature="0" * 32,
        finding_signature="0" * 16,
        reason="accepted for now",
        waived_by="mallory",
        waived_at=datetime.now(UTC),
    )
    adapter = YamlWaiverAdapter()
    assert adapter.verify(sign_waiver(waiver, private_key, signer), approvers)
    forged = sign_waiver(waiver.model_copy(update={"waived_by": "alice"}), private_key, signer)
    assert not adapter.verify(forged, approvers)


@pytest.mark.parametrize(("host", "blocked"), [("100.64.0.1", True), ("10.0.0.1", True), ("140.82.112.3", False)])
def test_only_public_addresses_are_cloned_from(host: str, blocked: bool) -> None:
    assert _is_private_ip(host) is blocked


def test_plugin_hook_does_not_run_code_in_a_file_name(tmp_path: Path) -> None:
    hooks = json.loads((_ROOT / ".claude-plugin/hooks/hooks.json").read_text())
    event = json.dumps({"tool_input": {"file_path": 'src/"$(touch pwned)`touch pwned`".py'}})
    for hook in hooks["hooks"]["PostToolUse"][0]["hooks"]:
        subprocess.run(["bash", "-c", hook["command"]], input=event, text=True, cwd=tmp_path, check=False)  # noqa: S603, S607
    assert not (tmp_path / "pwned").exists()


def test_folder_warning_hides_a_token_in_the_name(caplog: pytest.LogCaptureFixture) -> None:
    token = "ghp_" + "a1B2" * 9
    _warn_unlisted(PermissionError(13, "denied", f"/repo/{token}\x1b[2J"))
    assert "not reviewed: /repo/" in caplog.text
    assert token not in caplog.text
    assert "\x1b" not in caplog.text
