"""Heuristic source-file selection for specialist agent prompts.

Layer 2 — use case. Lives here (not in ``infrastructure/``) because the
ranking is **domain logic**: it codifies which files most likely carry the
architecture / security / quality signal a specialist agent needs to do
its job. The composition root only orchestrates I/O against the ranking.

The root README comes first, so no agent reports it as missing. Then the
tiers, highest priority first:

1. **Entry points** — files whose stem is one of ``main``, ``app``,
   ``index``, ``server``, ``cli``, ``__main__`` and whose extension is a
   known source language. These are the agent's ground-zero anchors.
2. **Configuration manifests** — ``pyproject.toml``, ``package.json``,
   ``Cargo.toml``, ``go.mod``. They expose dependencies and toolchain.
3. **Deploy and CI files** — Dockerfiles, shell scripts and pipeline files, at
   most ``MAX_OPS_FILES``. They keep their slots even when tiers 1 and 2 are
   long, because no other tier would ever show them.
4. **First-party source** — paths under ``src/``, ``lib/``, ``app/``,
   ``pkg/``, ``cmd/`` with a known source extension.
5. **Other source** — any remaining file with a known source extension.

Files outside these tiers are excluded entirely. A repository with nothing in
tiers 1, 2, 4 and 5 gets an empty list, README or not: the pipeline then reads the files
the plan names, whatever their language.

Caps:
    - At most ``MAX_HEURISTIC_FILES`` files surface to the prompt.
    - At most ``MAX_HEURISTIC_TOKENS`` total tokens — the caller enforces.
"""

from __future__ import annotations

from itertools import zip_longest
from pathlib import Path

# Public caps — callers in the composition root layer enforce them
# against the ranked output (file-count cap on slicing, token cap as
# a streaming sum during the read loop).
MAX_HEURISTIC_FILES: int = 20
MAX_HEURISTIC_TOKENS: int = 100_000
# Slots kept for deploy and CI files, which would otherwise come after all code
# and never be read on a large repository.
MAX_OPS_FILES: int = 5
# Files the plan may add on top of the ranking. They push out the lowest-ranked.
MAX_PLANNED_FILES: int = 10
# A low estimate for code, so a swap never grows the prompt past the token cap.
_CHARS_PER_TOKEN: int = 3
# About 10K tokens. A longer README must not crowd out the source code.
MAX_README_CHARS: int = 40_000


_SOURCE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".ts",
        ".js",
        ".tsx",
        ".jsx",
        ".go",
        ".rs",
        ".java",
        ".rb",
    }
)
_ENTRY_STEMS: frozenset[str] = frozenset(
    {
        "main",
        "app",
        "index",
        "server",
        "cli",
        "__main__",
    }
)
_CONFIG_NAMES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "package.json",
        "Cargo.toml",
        "go.mod",
    }
)
_README_SUFFIXES: frozenset[str] = frozenset({"", ".md", ".rst", ".txt", ".adoc"})
_SHELL_EXTENSIONS: frozenset[str] = frozenset({".sh", ".bash", ".zsh", ".ksh"})
_CONTAINER_STEMS: frozenset[str] = frozenset({"dockerfile", "containerfile"})
# Matched on the whole path: these only mean something in this exact place.
_CI_PATHS: frozenset[str] = frozenset(
    {
        "action.yml",
        "action.yaml",
        ".gitlab-ci.yml",
        ".circleci/config.yml",
        ".travis.yml",
        "azure-pipelines.yml",
        "bitbucket-pipelines.yml",
        "Jenkinsfile",
    }
)
_CI_FOLDERS: tuple[str, ...] = (".github/workflows/", ".github/actions/")
_YAML_EXTENSIONS: frozenset[str] = frozenset({".yml", ".yaml"})
_SOURCE_PREFIXES: tuple[str, ...] = ("src/", "lib/", "app/", "pkg/", "cmd/")


def is_root_readme(path: str) -> bool:
    """Tell whether ``path`` is a README at the top of the repository."""
    p = Path(path)
    return len(p.parts) == 1 and p.stem.lower() == "readme" and p.suffix.lower() in _README_SUFFIXES


def shorten_readme(content: str) -> str:
    """Cut an overlong README and say so, so the rest is not taken as missing."""
    hidden = len(content) - MAX_README_CHARS
    if hidden <= 0:
        return content
    return f"{content[:MAX_README_CHARS]}\n[README continues: {hidden} more characters not shown]"


def _is_container_file(path: Path) -> bool:
    """Match ``Dockerfile``, ``Dockerfile.prod`` and ``api.dockerfile``."""
    name = path.name.lower()
    return name.split(".")[0] in _CONTAINER_STEMS or path.suffix.lower() == ".dockerfile"


def _is_ci_file(path: str) -> bool:
    """Match the pipeline files of the common CI services."""
    return path in _CI_PATHS or (path.startswith(_CI_FOLDERS) and Path(path).suffix in _YAML_EXTENSIONS)


def is_ops_file(path: str) -> bool:
    """Tell whether ``path`` is a shell script, container file or CI pipeline."""
    p = Path(path)
    if p.suffix in _SOURCE_EXTENSIONS:
        return False
    return _is_container_file(p) or p.suffix.lower() in _SHELL_EXTENSIONS or _is_ci_file(path)


def _pick_ops_files(file_tree: list[str]) -> list[str]:
    """Return up to ``MAX_OPS_FILES`` files, taking turns between the three kinds.

    Taking turns keeps a folder full of workflows from hiding the one
    Dockerfile. Files nearest the top of the repository go first.
    """
    by_depth = sorted(filter(is_ops_file, file_tree), key=lambda f: (f.count("/"), f))
    containers = [f for f in by_depth if _is_container_file(Path(f))]
    scripts = [f for f in by_depth if Path(f).suffix.lower() in _SHELL_EXTENSIONS]
    pipelines = [f for f in by_depth if _is_ci_file(f)]
    turns = zip_longest(containers, scripts, pipelines)
    picked = dict.fromkeys(f for turn in turns for f in turn if f is not None)
    return list(picked)[:MAX_OPS_FILES]


def prioritize_source_files(file_tree: list[str]) -> list[str]:
    """Rank a file tree by signal density for specialist agent prompts.

    Pure function — given the same ``file_tree`` always returns the same
    ordering and never mutates the input list.

    Args:
        file_tree: Repository-relative paths from ``GitPort.get_file_tree``.

    Returns:
        A list of paths in priority order. Files outside every tier are
        excluded entirely. The caller decides how many to actually read
        (typically ``MAX_HEURISTIC_FILES``).
    """
    tiers: tuple[list[str], list[str], list[str], list[str]] = ([], [], [], [])
    for path in file_tree:
        p = Path(path)
        if p.stem in _ENTRY_STEMS and p.suffix in _SOURCE_EXTENSIONS:
            tiers[0].append(path)
        elif p.name in _CONFIG_NAMES:
            tiers[1].append(path)
        elif any(path.startswith(d) for d in _SOURCE_PREFIXES) and p.suffix in _SOURCE_EXTENSIONS:
            tiers[2].append(path)
        elif p.suffix in _SOURCE_EXTENSIONS:
            tiers[3].append(path)
    if not any(tiers):
        return []
    readme = [f for f in file_tree if is_root_readme(f)][:1]
    head = readme + tiers[0] + tiers[1]
    return _with_ops_files(head, tiers[2] + tiers[3], _pick_ops_files(file_tree))


def add_planned_files(ranked: dict[str, str], planned: dict[str, str]) -> dict[str, str]:
    """Add the files the plan asked for, dropping the lowest-ranked to make room.

    The result keeps to ``MAX_HEURISTIC_FILES`` and to the size ``ranked``
    already had. Planned files get at most half of that size.
    """
    budget = max(_total_chars(ranked), MAX_HEURISTIC_TOKENS * _CHARS_PER_TOKEN)
    extra: dict[str, str] = {}
    for path, text in planned.items():
        if len(extra) < MAX_PLANNED_FILES and _total_chars(extra) + len(text) <= budget // 2:
            extra[path] = text
    kept = dict(ranked)
    while kept and (len(kept) + len(extra) > MAX_HEURISTIC_FILES or _total_chars(kept) + _total_chars(extra) > budget):
        kept.popitem()
    return kept | extra


def _total_chars(files: dict[str, str]) -> int:
    return sum(map(len, files.values()))


def _with_ops_files(head: list[str], source: list[str], ops: list[str]) -> list[str]:
    """Put ``ops`` after ``head``, but always inside the files that get read."""
    ranked = head + source
    at = min(len(head), MAX_HEURISTIC_FILES - len(ops))
    return ranked[:at] + ops + ranked[at:]


__all__ = [
    "MAX_HEURISTIC_FILES",
    "MAX_HEURISTIC_TOKENS",
    "MAX_OPS_FILES",
    "MAX_PLANNED_FILES",
    "MAX_README_CHARS",
    "add_planned_files",
    "is_ops_file",
    "is_root_readme",
    "prioritize_source_files",
    "shorten_readme",
]
