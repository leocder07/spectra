"""The pre-commit hook must scan the whole repository on every commit."""

from __future__ import annotations

from pathlib import Path

import yaml

HOOKS_FILE = Path(__file__).resolve().parents[1] / ".pre-commit-hooks.yaml"


def test_hook_scans_the_whole_repo_on_every_commit() -> None:
    # A path filter would miss edits to the target of a symlinked AGENTS.md.
    (hook,) = yaml.safe_load(HOOKS_FILE.read_text(encoding="utf-8"))
    assert hook["id"] == "spectra-ai-lint"
    assert hook["entry"] == "spectra ai-lint"
    assert hook["pass_filenames"] is False
    assert hook["always_run"] is True
    assert "files" not in hook
