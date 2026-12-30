"""The dependency rule from CLAUDE.md: source imports only point inward.

Walks the whole syntax tree, so imports inside functions and under
``TYPE_CHECKING`` count too.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).parent.parent / "src" / "spectra"
_LAYERS = {"entities": 1, "use_cases": 2, "adapters": 3, "infrastructure": 4}


def _imported_modules(node: ast.AST, package: tuple[str, ...]) -> Iterator[str]:
    """Yield absolute names for one node; ``package`` resolves relative imports."""
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom):
        parents = package[: len(package) - node.level + 1] if node.level else ()
        base = ".".join((*parents, *filter(None, [node.module])))
        yield base
        yield from (f"{base}.{alias.name}" for alias in node.names)


def _outward_imports(source: str, module_path: Path) -> list[str]:
    """List imports in ``source`` that reach a layer outside its own."""
    own_layer = _LAYERS[module_path.parts[0]]
    package = ("spectra", *module_path.parts[:-1])
    found = set()
    for node in ast.walk(ast.parse(source)):
        for name in _imported_modules(node, package):
            parts = name.split(".")
            if parts[0] == "spectra" and len(parts) > 1 and _LAYERS.get(parts[1], 0) > own_layer:
                found.add(f"{module_path}:{getattr(node, 'lineno', 0)} imports spectra.{parts[1]}")
    return sorted(found)


@pytest.mark.parametrize("layer", _LAYERS)
def test_layer_only_imports_inward(layer: str) -> None:
    files = sorted((_PACKAGE / layer).rglob("*.py"))
    assert files
    outward = [hit for f in files for hit in _outward_imports(f.read_text("utf-8"), f.relative_to(_PACKAGE))]
    assert outward == []


@pytest.mark.parametrize(
    "source",
    [
        "from spectra.infrastructure.main import cli",
        "from spectra import infrastructure",
        "import spectra.infrastructure.main",
        "from ..infrastructure import main",
        "def f():\n    from spectra.infrastructure.main import cli",
        "if TYPE_CHECKING:\n    from spectra.infrastructure.main import cli",
    ],
)
def test_check_sees_every_import_form(source: str) -> None:
    assert _outward_imports(source, Path("adapters/example.py"))
