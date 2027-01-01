"""Manifest-format detectors for SBOM emission (Layer 2, Q4 #58).

Three detectors in this slice:
- ``detect_python_components``: PEP 621 ``pyproject.toml``
- ``detect_npm_components``: ``package.json``
- ``detect_go_components``: ``go.mod`` ``require`` lines

Six other formats (``requirements.txt``, ``Cargo.toml``, ``pom.xml``,
``build.gradle``, ``Gemfile``, ``composer.json``) and lockfile transitive
parsing land in follow-up PRs. A manifest that cannot be read or parsed is
skipped; every other manifest is still listed.

A component carries a version only when the manifest names one. A range such
as ``>=1,<2``, ``^1.2.3`` or ``1.x`` names none, so its version is ``None``.

Detectors are pure functions taking ``(file_paths, file_reader)`` —
no I/O of their own; the caller (use case or pipeline stage) threads
in a reader closure. This keeps the detector layer testable without
touching the disk.
"""

from __future__ import annotations

import json
import logging
import re
import tomllib
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath
from urllib.parse import quote

from spectra.entities.sbom import SbomComponent

_LOG = logging.getLogger("spectra.sbom")

FileReader = Callable[[str], str]
_Declared = tuple[str, str | None]
"""One declared dependency: name, and version when the manifest pins one."""

# Name, optional extras, then the version part. Markers are cut off before.
_PEP508 = re.compile(r"^([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*(.*)$")
_PEP440_PIN = re.compile(r"^\(?\s*={2,3}\s*([^\s,;*()]+)\s*\)?$")
_NPM_VERSION = re.compile(r"^=?\s*v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$")
_NPM_ALIAS = re.compile(r"^npm:(@?[^@]+)(?:@(.*))?$")
_NPM_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")
_GO_BLOCK = re.compile(r"^(\w+)\s*\($")
_GO_MODULE = re.compile(r'^"?([^\s"]+)"?\s+(v[\w.+-]+)$')


def _collect(
    manifest: str,
    file_paths: tuple[str, ...],
    read_components: Callable[[str], tuple[SbomComponent, ...]],
) -> tuple[SbomComponent, ...]:
    """Parse each file named ``manifest``, skipping the ones that fail."""
    out: list[SbomComponent] = []
    for path in file_paths:
        if PurePosixPath(path).name != manifest:
            continue
        try:
            out.extend(read_components(path))
        except (OSError, ValueError, RecursionError, KeyError) as exc:  # bad TOML, JSON and UTF-8 are ValueErrors
            _LOG.warning("SBOM: skipped a %s that could not be read: %s", manifest, type(exc).__name__)
    return tuple(out)


def _table(value: object, key: str) -> dict[str, object]:
    """Return ``value[key]`` when both are mappings, else an empty one."""
    inner = value.get(key) if isinstance(value, dict) else None
    return inner if isinstance(inner, dict) else {}


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _purl(kind: str, name: str, version: str | None) -> str:
    """Build a package URL; every part is percent-encoded as the spec asks."""
    base = f"pkg:{kind}/{quote(name, safe='/')}"
    return f"{base}@{quote(version, safe='')}" if version else base


# ── Python (pyproject.toml) ────────────────────────────────────


def detect_python_components(file_paths: tuple[str, ...], file_reader: FileReader) -> tuple[SbomComponent, ...]:
    """Detect PyPI components from PEP 621 required and optional dependencies."""

    def read(path: str) -> tuple[SbomComponent, ...]:
        declared = filter(None, map(_parse_pep508, _python_specs(tomllib.loads(file_reader(path)))))
        return tuple(
            SbomComponent(
                purl=_purl("pypi", name, version), name=name, version=version, ecosystem="pypi", evidence_path=path
            )
            for name, version in declared
        )

    return _collect("pyproject.toml", file_paths, read)


def _python_specs(doc: dict[str, object]) -> list[str]:
    project = _table(doc, "project")
    specs = _strings(project.get("dependencies"))
    for group in _table(project, "optional-dependencies").values():
        specs += _strings(group)
    return specs


def _parse_pep508(spec: str) -> _Declared | None:
    """Return the normalised name, and the version when ``==`` pins exactly one."""
    match = _PEP508.match(spec.split(";", 1)[0].strip())
    if match is None:
        return None
    pin = _PEP440_PIN.match(match.group(2).strip())
    name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
    return name, pin.group(1) if pin else None


# ── JavaScript (package.json) ──────────────────────────────────


def detect_npm_components(file_paths: tuple[str, ...], file_reader: FileReader) -> tuple[SbomComponent, ...]:
    """Detect npm components from every dependency section that gets installed."""

    def read(path: str) -> tuple[SbomComponent, ...]:
        doc = json.loads(file_reader(path))
        specs = [item for section in _NPM_SECTIONS for item in _table(doc, section).items()]
        declared = [_parse_npm(name, spec) for name, spec in specs if name and isinstance(spec, str)]
        return tuple(
            SbomComponent(
                purl=_purl("npm", name, version), name=name, version=version, ecosystem="npm", evidence_path=path
            )
            for name, version in declared
        )

    return _collect("package.json", file_paths, read)


def _parse_npm(name: str, spec: str) -> _Declared:
    """Return the package that gets installed, and its version when ``spec`` names exactly one."""
    alias = _NPM_ALIAS.match(spec.strip())
    if alias:
        name, spec = alias.group(1), alias.group(2) or ""
    version = _NPM_VERSION.match(spec.strip())
    return name, version.group(1) if version else None


# ── Go (go.mod) ─────────────────────────────────────────────────


def detect_go_components(file_paths: tuple[str, ...], file_reader: FileReader) -> tuple[SbomComponent, ...]:
    """Detect Go modules from the ``require`` lines of ``go.mod``."""

    def read(path: str) -> tuple[SbomComponent, ...]:
        matches = filter(None, map(_GO_MODULE.match, _go_requirements(file_reader(path))))
        return tuple(
            SbomComponent(
                # The package URL spec lowercases Go names; ``name`` keeps the real one.
                purl=_purl("golang", match[1].lower(), match[2]),
                name=match[1],
                version=match[2],
                ecosystem="go",
                evidence_path=path,
            )
            for match in matches
        )

    return _collect("go.mod", file_paths, read)


def _go_requirements(text: str) -> Iterator[str]:
    """Yield ``<module> <version>`` per requirement; ``replace``, ``exclude`` and ``retract`` are left out."""
    block = ""
    for raw in text.splitlines():
        line = raw.split("//", 1)[0].strip()
        opening = _GO_BLOCK.match(line)
        if opening:
            block = opening.group(1)
        elif line == ")":
            block = ""
        elif block == "require":
            yield line
        elif not block and line.startswith(("require ", "require\t")):
            yield line.removeprefix("require").strip()


# ── Aggregator ──────────────────────────────────────────────────


def detect_all_components(file_paths: tuple[str, ...], file_reader: FileReader) -> tuple[SbomComponent, ...]:
    """Run every detector and join the results."""
    return (
        detect_python_components(file_paths, file_reader)
        + detect_npm_components(file_paths, file_reader)
        + detect_go_components(file_paths, file_reader)
    )


__all__ = [
    "detect_all_components",
    "detect_go_components",
    "detect_npm_components",
    "detect_python_components",
]
