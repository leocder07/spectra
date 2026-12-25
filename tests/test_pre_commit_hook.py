"""The pre-commit hook must run whenever a file ai-lint reads is changed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from spectra.use_cases import ai_lint_paths as paths

HOOKS = yaml.safe_load((Path(__file__).resolve().parents[1] / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
HOOK = HOOKS[0]
SCOPE_GLOBS = (*paths._INSTRUCTION_GLOBS, *paths._WORKFLOW_GLOBS, *paths._ACTION_GLOBS)


@pytest.mark.parametrize(
    "path",
    [
        *(glob.replace("*", "x") for glob in SCOPE_GLOBS),
        *paths._INSTRUCTION_NAMES,
        *(f"pkg/{name}" for name in paths._INSTRUCTION_NAMES),
        ".cursor",  # a directory replaced by a symlink
    ],
)
def test_hook_runs_for_every_in_scope_path(path: str) -> None:
    assert re.search(HOOK["files"], path)


@pytest.mark.parametrize("path", ["src/main.py", "docs/AGENTS.md.txt", "sub/action.yml", ".githubx/a.yml"])
def test_hook_skips_unrelated_files(path: str) -> None:
    assert not re.search(HOOK["files"], path)


def test_hook_scans_the_whole_repo_and_sees_symlinks() -> None:
    assert HOOK["entry"] == "spectra ai-lint"
    assert HOOK["pass_filenames"] is False
    assert HOOK["types"] == []
