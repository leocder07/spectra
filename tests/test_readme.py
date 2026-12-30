"""README checks: local links resolve, and the PyPI copy has no relative links."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_README = (_ROOT / "README.md").read_text(encoding="utf-8")
_LINK = re.compile(r"\]\(([^)\s]+)\)|\b(?:src|srcset|href)=\"([^\"]+)\"")

_spec = importlib.util.spec_from_file_location("pypi_readme", _ROOT / "scripts/pypi_readme.py")
assert _spec is not None
assert _spec.loader is not None
pypi_readme = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pypi_readme)


def _targets(text: str) -> list[str]:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    return [a or b for a, b in _LINK.findall(text)]


def _slug(heading: str) -> str:
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def test_relative_links_point_at_files() -> None:
    local = [t for t in _targets(_README) if not t.startswith(("http", "#", "mailto:"))]
    assert local
    assert [t for t in local if not (_ROOT / t.split("#")[0]).exists()] == []


def test_section_links_point_at_headings() -> None:
    anchors = {_slug(h) for h in re.findall(r"^#+ (.+)$", _README, re.MULTILINE)}
    sections = [t[1:] for t in _targets(_README) if t.startswith("#")]
    assert set(sections) <= anchors


def test_disclaimer_heading_exists() -> None:
    """Every report links to ``README#disclaimer``."""
    assert re.search(r"^#+ Disclaimer$", _README, re.MULTILINE)


def test_pypi_copy_has_no_relative_links() -> None:
    result = pypi_readme.absolutize(_README, "v1.2.3")
    assert [t for t in _targets(result) if not t.startswith(("http", "#", "mailto:"))] == []
    base = "https://raw.githubusercontent.com/leocder07/spectra/v1.2.3/docs/assets/"
    assert f'srcset="{base}header-dark.svg"' in result
    assert f'src="{base}header-light.svg"' in result
    assert "https://github.com/leocder07/spectra/blob/v1.2.3/CONTRIBUTING.md" in result


def test_pypi_copy_leaves_code_blocks_alone() -> None:
    text = "[a](b.md)\n\n```md\n[a](b.md)\n```\n"
    assert "```md\n[a](b.md)\n```" in pypi_readme.absolutize(text, "v1")
