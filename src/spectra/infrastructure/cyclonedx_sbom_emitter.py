"""``CycloneDxSbomEmitter`` — write an ``SbomManifest`` as CycloneDX 1.5 JSON (Q4 #58).

Builds the JSON document manually rather than pulling in
``cyclonedx-python-lib`` — the schema is small enough that the
adapter cost is lower than the dep-management cost (transitive supply
chain, version pinning, lockfile churn).

Schema reference: CycloneDX 1.5 (the 2024 standard).
https://cyclonedx.org/docs/1.5/json/

The emitter targets the load-bearing fields auditors and SCA tools
read first:

- ``bomFormat`` + ``specVersion`` + ``serialNumber`` + ``version`` —
  document identity. ``serialNumber`` is a new random URN for
  each file written, as the schema asks.
- ``metadata.tools`` — the Spectra version that wrote the file.
- ``metadata.component`` — root component representing the analysed
  repo (so the SBOM is self-describing).
- ``components[]`` — one row per ``purl``, because ``bom-ref`` must be
  unique. ``evidence.identity`` lists every manifest that declares it.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from pathlib import Path

    from spectra.entities.sbom import SbomComponent, SbomManifest

_GITHUB_REPO = re.compile(
    r"^(?:https://(?:[^/@]*@)?|ssh://git@|git@)github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.IGNORECASE
)


class CycloneDxSbomEmitter:
    """Layer 4 adapter that serializes ``SbomManifest`` to CycloneDX 1.5 JSON."""

    def emit(self, manifest: SbomManifest, out_path: Path) -> None:
        """Write the SBOM JSON to ``out_path``.

        Overwrites any existing file. The caller is responsible for
        choosing a sibling-of-report path (``<report>.cdx.json``).
        """
        doc = self._build_document(manifest)
        out_path.write_text(json.dumps(doc, indent=2, sort_keys=False), encoding="utf-8")

    def _build_document(self, manifest: SbomManifest) -> dict[str, object]:
        return {
            "bomFormat": "CycloneDX",
            "specVersion": "1.5",
            "serialNumber": f"urn:uuid:{uuid.uuid4()}",
            "version": 1,
            "metadata": self._build_metadata(manifest),
            "components": self._build_components(manifest.components),
        }

    def _build_metadata(self, manifest: SbomManifest) -> dict[str, object]:
        return {
            "timestamp": manifest.generated_at.isoformat(),
            "tools": {
                "components": [
                    {"type": "application", "name": "spectra-ai", "version": manifest.spectra_version},
                ],
            },
            "component": {
                "type": "application",
                "name": manifest.repo_name,
                "purl": self._root_purl(manifest),
            },
        }

    @staticmethod
    def _root_purl(manifest: SbomManifest) -> str:
        # The analysed repo is itself a "component" in CycloneDX terms.
        # GitHub URLs have their own purl type; anything else is generic.
        github = _GITHUB_REPO.match(manifest.repo_url)
        if github:
            return f"pkg:github/{github[1]}/{github[2]}".lower()
        return f"pkg:generic/{quote(manifest.repo_name, safe='')}"

    def _build_components(self, components: tuple[SbomComponent, ...]) -> list[dict[str, object]]:
        """Join the components that share a purl, keeping every manifest path."""
        paths: dict[str, dict[str, None]] = {}
        first: dict[str, SbomComponent] = {}
        for component in components:
            first.setdefault(component.purl, component)
            paths.setdefault(component.purl, {})[component.evidence_path] = None
        return [self._build_component(c, tuple(paths[purl])) for purl, c in first.items()]

    @staticmethod
    def _build_component(component: SbomComponent, paths: tuple[str, ...]) -> dict[str, object]:
        row: dict[str, object] = {
            "type": "library",
            "bom-ref": component.purl,
            "purl": component.purl,
            "name": component.name,
            "evidence": {
                "identity": {
                    "field": "purl",
                    "confidence": 1.0,
                    "methods": [{"technique": "manifest-analysis", "confidence": 1.0, "value": path} for path in paths],
                },
            },
        }
        if component.version is not None:
            row["version"] = component.version
        return row


__all__ = ["CycloneDxSbomEmitter"]
