"""The JSON report format: version, schema, finding signatures and receipts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spectra.adapters.cli_controller import app, set_verifier
from spectra.adapters.json_report import REPORT_FORMAT_VERSION, build_json_payload
from spectra.adapters.report_schema import SCHEMA_FILE, build_report_schema
from spectra.entities.models import (
    AnalysisReport,
    Classification,
    FileLocation,
    Finding,
    ScoreCard,
    compute_finding_signature,
)
from spectra.infrastructure.receipt_signer import InMemoryKeyStore, ReceiptSigner, verify_receipt

_SCHEMA_PATH = Path(__file__).parents[2] / "docs" / "schemas" / SCHEMA_FILE


def _finding(line: int = 12) -> Finding:
    return Finding(
        id=f"sec-{line:03d}",
        dimension="security",
        severity="high",
        title="Key in source",
        description="A key is written in the file.",
        location=FileLocation(file_path="src/app.py", line_start=line),
        recommendation="Read it from the environment.",
        agent_role="security",
        confidence=0.9,
        rule_id="hardcoded-secret",
    )


def _report(classification: Classification = "confidential") -> AnalysisReport:
    return AnalysisReport(
        repo_url="https://example.com/r",
        repo_name="r",
        score_card=ScoreCard(overall_score=90.0, overall_grade="A", dimensions=(), total_findings=2),
        findings=(_finding(12), _finding(40)),
        analysis_duration_seconds=1.0,
        total_tokens_used=100,
        total_cost_usd=0.01,
        agents_used=("security",),
        classification=classification,
    )


def test_published_schema_matches_the_models() -> None:
    """On failure: run ``python scripts/report_schema.py`` and read
    "Changing the report format" in docs/protocol.md."""
    assert json.loads(_SCHEMA_PATH.read_text(encoding="utf-8")) == build_report_schema()


@pytest.mark.parametrize("classification", ["confidential", "public"])
def test_schema_names_every_field_in_the_file(classification: Classification) -> None:
    payload = build_json_payload(_report(classification))
    properties = build_report_schema()["properties"]
    assert isinstance(properties, dict)
    assert set(payload) == set(properties)
    assert payload["format_version"] == REPORT_FORMAT_VERSION


def test_findings_carry_the_signature_waivers_use() -> None:
    findings = build_json_payload(_report())["findings"]
    assert isinstance(findings, list)
    expected = compute_finding_signature("src/app.py", "hardcoded-secret", "high")
    # Shared on purpose: one waiver covers the rule in that file.
    assert [f["finding_signature"] for f in findings] == [expected, expected]


def test_public_report_has_no_signatures() -> None:
    assert "finding_signature" not in json.dumps(build_json_payload(_report("public")))


@pytest.mark.parametrize(("version", "exit_code"), [(REPORT_FORMAT_VERSION, 0), ("9.9", 1)])
def test_receipt_covers_the_new_fields(tmp_path: Path, version: str, exit_code: int) -> None:
    keystore = InMemoryKeyStore(public_key_path=tmp_path / "receipt.pub")
    report = _report()
    signed = report.model_copy(update={"receipt": ReceiptSigner(keystore, build_json_payload).sign(report)})
    path = tmp_path / "report.json"
    path.write_text(json.dumps({**build_json_payload(signed), "format_version": version}), encoding="utf-8")
    set_verifier(verify_receipt)
    result = CliRunner().invoke(app, ["verify", str(path), "--key", str(keystore.public_key_path)])
    assert result.exit_code == exit_code, result.output
