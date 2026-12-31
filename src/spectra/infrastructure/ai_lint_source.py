"""Filesystem source for ``spectra ai-lint`` — implements ``AgentFileSourcePort``.

Layer 4. Walks the scan root, reads in-scope files and parses YAML into
position-preserving :class:`ScanNode` trees. It reads bytes only: it never
executes, imports or starts anything it finds.

Hardening (fail closed — every refusal becomes a finding, not a skip):
    - ``os.walk(followlinks=False)``; a symlinked file is read only when it
      resolves to a regular file inside the root, and a symlinked directory
      in agent-config locations is reported, not followed.
    - Only regular files under 1 MB are read (no FIFOs or devices).
    - Ignore files are NOT applied: a PR must not be able to hide its own
      workflow or AGENTS.md by adding an ignore line.
    - YAML is composed with ``SafeLoader``; conversion is capped by node count
      and depth (alias bombs), and duplicate keys are refused because YAML
      parsers disagree on which value wins.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Final

import yaml

from spectra.entities.ai_lint import AgentFile, AgentFileBundle, AgentFileKind, ScanEntry, ScanNode
from spectra.use_cases.ai_lint_paths import classify_path, unanalysed_label

_MAX_BYTES: Final[int] = 1_048_576
# Links to one large file could otherwise be loaded thousands of times.
_MAX_TOTAL_CHARS: Final[int] = 32 * _MAX_BYTES
_MAX_NODES: Final[int] = 20_000
_MAX_DEPTH: Final[int] = 64
_PRUNED_DIRS: Final[frozenset[str]] = frozenset(
    {".git", "node_modules", ".venv", "venv", ".tox", "__pycache__", ".mypy_cache", ".ruff_cache"}
)
_AGENT_DIR_PREFIXES: Final[tuple[str, ...]] = (".github", ".claude", ".cursor", ".windsurf", ".amazonq")


class AiLintParseError(Exception):
    """Raised internally when a YAML file cannot be turned into a ScanNode tree."""


class FileAgentSource:
    """Collect in-scope agent and workflow files under a directory."""

    def collect(self, root: str) -> AgentFileBundle:
        """Walk ``root`` and return every in-scope file plus unanalysed config paths."""
        base = Path(root).resolve()
        files: list[AgentFile] = []
        unanalysed: set[str] = set()
        budget = _MAX_TOTAL_CHARS
        for rel, problem in _walk(base):
            if problem:
                files.append(AgentFile(path=rel, kind="instructions", problem=problem))
                continue
            kind = classify_path(rel)
            if kind is not None:
                files.append(_load(base, rel, kind) if budget > 0 else _over_budget(rel, kind))
                budget -= len(files[-1].text or "")
            elif label := unanalysed_label(rel):
                unanalysed.add(label)
        return AgentFileBundle(files=tuple(files), unanalysed=tuple(sorted(unanalysed)))


def _walk(base: Path) -> list[tuple[str, str]]:
    """Return ``(relative_path, problem)`` for every file, sorted.

    ``problem`` is "" for a normal file. Symlinked agent-config directories
    and directories that could not be listed are returned with a problem so
    the scan fails closed instead of treating a missing subtree as clean.
    """
    found: list[tuple[str, str]] = []

    def on_error(exc: OSError) -> None:
        failed = Path(exc.filename) if exc.filename else base
        rel = failed.relative_to(base).as_posix() if failed.is_relative_to(base) else str(failed)
        found.append((rel, "directory could not be listed"))

    for dirpath, dirnames, filenames in os.walk(base, followlinks=False, onerror=on_error):
        dirnames[:] = sorted(d for d in dirnames if d not in _PRUNED_DIRS)
        rel_dir = Path(dirpath).relative_to(base)
        found.extend(_symlinked_agent_dirs(Path(dirpath), rel_dir, dirnames))
        found.extend(((rel_dir / name).as_posix(), "") for name in filenames)
    return sorted(found)


def _symlinked_agent_dirs(dirpath: Path, rel_dir: Path, dirnames: list[str]) -> list[tuple[str, str]]:
    links = [name for name in dirnames if (dirpath / name).is_symlink()]
    rels = [(rel_dir / name).as_posix() for name in links]
    return [(rel, "symlinked directory; not followed") for rel in rels if rel.startswith(_AGENT_DIR_PREFIXES)]


def _over_budget(rel: str, kind: AgentFileKind) -> AgentFile:
    return AgentFile(path=rel, kind=kind, problem="not read: the agent files are too large in total")


def _load(base: Path, rel: str, kind: AgentFileKind) -> AgentFile:
    raw, problem = _read_bytes(base, base / rel)
    if problem:
        return AgentFile(path=rel, kind=kind, problem=problem)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return AgentFile(path=rel, kind=kind, problem="not valid UTF-8")
    if kind == "instructions":
        return AgentFile(path=rel, kind=kind, text=text)
    try:
        tree = parse_yaml_tree(text)
    except AiLintParseError as exc:
        return AgentFile(path=rel, kind=kind, text=text, problem=str(exc))
    return AgentFile(path=rel, kind=kind, text=text, tree=tree)


def _read_bytes(base: Path, path: Path) -> tuple[bytes, str]:
    """Read a regular in-root file; return ``(b"", reason)`` when refused."""
    try:
        target = path.resolve(strict=True)
        info = target.stat()
    except (OSError, RuntimeError):  # Python 3.12 raises RuntimeError for a link loop
        return b"", "broken symlink or unreadable path"
    if not target.is_relative_to(base):
        return b"", "symlink points outside the repository; not read"
    if not stat.S_ISREG(info.st_mode):
        return b"", "not a regular file"
    if info.st_size > _MAX_BYTES:
        return b"", f"larger than {_MAX_BYTES} bytes"
    try:
        return target.read_bytes(), ""
    except OSError:
        return b"", "unreadable file"


def parse_yaml_tree(text: str) -> ScanNode | None:
    """Parse one YAML document into a :class:`ScanNode` tree with line numbers.

    Raises:
        AiLintParseError: invalid YAML, multiple documents, duplicate keys,
            or a tree that exceeds the node or depth budget.
    """
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        msg = f"invalid YAML: {str(exc).splitlines()[0]}"
        raise AiLintParseError(msg) from exc
    except RecursionError as exc:
        msg = "YAML too deeply nested to parse"
        raise AiLintParseError(msg) from exc
    if root is None:
        return None
    return _convert(root, depth=0, budget=[_MAX_NODES])


def _convert(node: yaml.Node, depth: int, budget: list[int]) -> ScanNode:
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_DEPTH:
        msg = "YAML too large or too deeply nested (possible alias bomb)"
        raise AiLintParseError(msg)
    line = node.start_mark.line + 1
    if isinstance(node, yaml.MappingNode):
        return ScanNode(kind="map", line=line, entries=_convert_entries(node, depth, budget))
    if isinstance(node, yaml.SequenceNode):
        items = tuple(_convert(item, depth + 1, budget) for item in node.value)
        return ScanNode(kind="seq", line=line, items=items)
    return ScanNode(kind="scalar", line=line, scalar=str(node.value))


def _convert_entries(node: yaml.MappingNode, depth: int, budget: list[int]) -> tuple[ScanEntry, ...]:
    entries: list[ScanEntry] = []
    seen: set[str] = set()
    for key_node, value_node in node.value:
        key = str(key_node.value) if isinstance(key_node, yaml.ScalarNode) else ""
        if key in seen:
            msg = f"duplicate key '{key}' (YAML parsers disagree on which value wins)"
            raise AiLintParseError(msg)
        seen.add(key)
        value = _convert(value_node, depth + 1, budget)
        entries.append(ScanEntry(key=key, line=key_node.start_mark.line + 1, value=value))
    return tuple(entries)


__all__ = ["AiLintParseError", "FileAgentSource", "parse_yaml_tree"]
