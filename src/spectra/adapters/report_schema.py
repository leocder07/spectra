"""JSON Schema of the report file, built from the models that write it."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from spectra.adapters.json_report import REPORT_FORMAT_VERSION
from spectra.entities.models import AnalysisReport, Finding

SCHEMA_FILE: Final[str] = f"report-{REPORT_FORMAT_VERSION}.schema.json"
_SCHEMA_BASE: Final[str] = "https://raw.githubusercontent.com/leocder07/spectra/main/docs/schemas/"
_SAME_MAJOR: Final[str] = rf"^{REPORT_FORMAT_VERSION.partition('.')[0]}\.[0-9]+$"


class _Disclaimer(BaseModel, frozen=True):
    """The fixed notice every report carries."""

    model_config = ConfigDict(title="Disclaimer")

    text: str
    url: str


class _ReportFinding(Finding, frozen=True):
    """A finding as written to the file."""

    model_config = ConfigDict(title="Finding")

    finding_signature: str = Field(pattern=r"^[0-9a-f]{16}$")


class _ReportFile(AnalysisReport, frozen=True):
    """The whole file, as ``build_json_payload`` writes it."""

    model_config = ConfigDict(title="Spectra report")

    disclaimer: _Disclaimer
    format_version: str = Field(pattern=_SAME_MAJOR)
    findings: tuple[_ReportFinding, ...]


def build_report_schema() -> dict[str, object]:
    """Return the JSON Schema for files written by ``build_json_payload``.

    Unknown fields stay allowed, so a reader built for 1.0 accepts 1.1.
    """
    schema = _without_descriptions(_ReportFile.model_json_schema(mode="serialization"))
    header = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": f"{_SCHEMA_BASE}{SCHEMA_FILE}"}
    return {**header, **schema}


def _without_descriptions(node: dict[str, object]) -> dict[str, object]:
    """Drop docstring text, so rewording a docstring is not a format change."""
    return {key: _clean(value) for key, value in node.items() if not (key == "description" and isinstance(value, str))}


def _clean(value: object) -> object:
    """Apply ``_without_descriptions`` through nested dicts and lists."""
    if isinstance(value, dict):
        return _without_descriptions(value)
    return [_clean(item) for item in value] if isinstance(value, list) else value


__all__ = ["SCHEMA_FILE", "build_report_schema"]
