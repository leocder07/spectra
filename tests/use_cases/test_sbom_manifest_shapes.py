"""Manifest shapes that used to give wrong or missing SBOM rows."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from spectra.entities.sbom import SbomComponent, SbomManifest
from spectra.infrastructure.cyclonedx_sbom_emitter import CycloneDxSbomEmitter
from spectra.use_cases.sbom_detection import detect_all_components


def _detect(files: dict[str, str]) -> list[tuple[str, str | None]]:
    return [(c.purl, c.version) for c in detect_all_components(tuple(files), files.__getitem__)]


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("Typing_Extensions==4.1.0", ("pkg:pypi/typing-extensions@4.1.0", "4.1.0")),
        ("a[x, y] == 1.0 ; python_version == '3.12'", ("pkg:pypi/a@1.0", "1.0")),
        ("a; python_version == '3.12'", ("pkg:pypi/a", None)),
        ("a==1.*", ("pkg:pypi/a", None)),
        ("a>=1,<2", ("pkg:pypi/a", None)),
        ("a==1.0+cu118", ("pkg:pypi/a@1.0%2Bcu118", "1.0+cu118")),
        ("a @ https://x.test/a==9.zip", ("pkg:pypi/a", None)),
    ],
)
def test_python_specs(spec: str, expected: tuple[str, str | None]) -> None:
    assert _detect({"pyproject.toml": f'[project]\ndependencies = ["{spec}"]'}) == [expected]


def test_python_optional_dependencies() -> None:
    text = '[project]\nname = "x"\n[project.optional-dependencies]\ndev = ["pytest==8.0"]'
    assert _detect({"pyproject.toml": text}) == [("pkg:pypi/pytest@8.0", "8.0")]


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("=1.2.3", ("pkg:npm/a@1.2.3", "1.2.3")),
        ("~1.2.3", ("pkg:npm/a", None)),
        ("^1.2.3", ("pkg:npm/a", None)),
        (">=1.0.0 <2.0.0", ("pkg:npm/a", None)),
        ("1.x", ("pkg:npm/a", None)),
        ("^1.0.0 || ^2.0.0", ("pkg:npm/a", None)),
        ("workspace:*", ("pkg:npm/a", None)),
        ("owner/repo", ("pkg:npm/a", None)),
        ("npm:@real/b@2.0.0", ("pkg:npm/%40real/b@2.0.0", "2.0.0")),
        ("npm:@real/b@^2.0.0", ("pkg:npm/%40real/b", None)),
    ],
)
def test_npm_specs(spec: str, expected: tuple[str, str | None]) -> None:
    assert _detect({"package.json": json.dumps({"dependencies": {"a": spec}})}) == [expected]


def test_go_reads_only_requirements() -> None:
    text = """module example.com/me
require github.com/Azure/sdk v68.0.0+incompatible // indirect
// require example.com/commented v1.0.0
require (
\t"example.com/quoted" v1.1.0
)
exclude example.com/bad v1.0.0
replace (
\texample.com/old v1.0.0 => example.com/new v2.0.0
)
retract v0.9.0
"""
    assert _detect({"go.mod": text}) == [
        ("pkg:golang/github.com/azure/sdk@v68.0.0%2Bincompatible", "v68.0.0+incompatible"),
        ("pkg:golang/example.com/quoted@v1.1.0", "v1.1.0"),
    ]


def test_one_bad_manifest_does_not_hide_the_others() -> None:
    files = {
        "a/pyproject.toml": 'project = "text"',
        "b/pyproject.toml": "not = [toml",
        "c/pyproject.toml": '[project]\ndependencies = ["ok==1"]',
        "a/package.json": "[]",
        "b/package.json": '{"dependencies": {"ok": "1.0.0"}}',
        "my-package.json": '{"dependencies": {"other": "1.0.0"}}',
    }
    assert [purl for purl, _ in _detect(files)] == ["pkg:pypi/ok@1", "pkg:npm/ok@1.0.0"]


def test_a_manifest_the_reader_does_not_have_is_skipped() -> None:
    files = {"b/pyproject.toml": '[project]\ndependencies = ["ok==1"]'}
    paths = ("a/pyproject.toml", "b/pyproject.toml")
    assert [c.purl for c in detect_all_components(paths, files.__getitem__)] == ["pkg:pypi/ok@1"]


def _emit(tmp_path: Path, url: str, *paths: str) -> dict:
    parts = tuple(
        SbomComponent(purl="pkg:npm/é", name="é", version=None, ecosystem="npm", evidence_path=path) for path in paths
    )
    manifest = SbomManifest(
        repo_url=url, repo_name="my repo", components=parts, generated_at=datetime.now(UTC), spectra_version="1"
    )
    CycloneDxSbomEmitter().emit(manifest, tmp_path / "s.json")
    return json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))


def test_same_package_in_two_manifests_is_one_row(tmp_path: Path) -> None:
    (row,) = _emit(tmp_path, "/local", "a/package.json", "b/package.json")["components"]
    assert [m["value"] for m in row["evidence"]["identity"]["methods"]] == ["a/package.json", "b/package.json"]


@pytest.mark.parametrize(
    ("url", "purl"),
    [
        ("https://github.com/Owner/Repo.git", "pkg:github/owner/repo"),
        ("git@github.com:Owner/repo", "pkg:github/owner/repo"),
        ("https://gitlab.com/o/r", "pkg:generic/my%20repo"),
    ],
)
def test_root_purl_names_the_owner(tmp_path: Path, url: str, purl: str) -> None:
    assert _emit(tmp_path, url)["metadata"]["component"]["purl"] == purl
