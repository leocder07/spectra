"""Hostile-input tests for the ``spectra ai-lint`` filesystem source."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from spectra.infrastructure.ai_lint_source import AiLintParseError, FileAgentSource, parse_yaml_tree

WF = "on: pull_request\njobs: {}\n"


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _by_path(root: Path) -> dict[str, str]:
    bundle = FileAgentSource().collect(str(root))
    return {f.path: f.problem for f in bundle.files}


def test_collects_workflows_actions_and_instructions(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/ci.yml", WF)
    _write(tmp_path, ".github/actions/x/action.yml", "runs: {using: composite, steps: []}\n")
    _write(tmp_path, "AGENTS.md", "# hi\n")
    _write(tmp_path, "src/app.py", "print(1)\n")
    assert _by_path(tmp_path) == {
        ".github/actions/x/action.yml": "",
        ".github/workflows/ci.yml": "",
        "AGENTS.md": "",
    }


def test_ignore_files_do_not_hide_in_scope_paths(tmp_path: Path) -> None:
    _write(tmp_path, ".gitignore", ".github/\nAGENTS.md\n")
    _write(tmp_path, ".spectraignore", ".github/\n")
    _write(tmp_path, ".github/workflows/ci.yml", WF)
    _write(tmp_path, "AGENTS.md", "x\n")
    assert set(_by_path(tmp_path)) == {".github/workflows/ci.yml", "AGENTS.md"}


def test_symlink_outside_repo_is_reported_not_read(tmp_path: Path) -> None:
    secret = tmp_path.parent / f"{tmp_path.name}-secret.txt"
    secret.write_text("TOKEN=abc\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    os.symlink(secret, repo / "CLAUDE.md")
    files = FileAgentSource().collect(str(repo)).files
    assert files[0].problem == "symlink points outside the repository; not read"
    assert files[0].text == ""


def test_symlink_inside_repo_is_followed(tmp_path: Path) -> None:
    _write(tmp_path, "AGENTS.md", "rules\n")
    os.symlink(tmp_path / "AGENTS.md", tmp_path / "CLAUDE.md")
    files = {f.path: f for f in FileAgentSource().collect(str(tmp_path)).files}
    assert files["CLAUDE.md"].text == "rules\n"
    assert files["CLAUDE.md"].problem == ""


def test_symlinked_workflow_dir_is_reported(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere, "ci.yml", WF)
    (tmp_path / ".github").mkdir()
    os.symlink(elsewhere, tmp_path / ".github" / "workflows")
    assert _by_path(tmp_path) == {".github/workflows": "symlinked directory; not followed"}


def test_oversized_file_fails_closed(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/big.yml", WF + " " * 1_100_000)
    assert _by_path(tmp_path)[".github/workflows/big.yml"].startswith("larger than")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX only")
def test_fifo_is_not_opened(tmp_path: Path) -> None:
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    os.mkfifo(tmp_path / ".github" / "workflows" / "pipe.yml")
    assert _by_path(tmp_path)[".github/workflows/pipe.yml"] == "not a regular file"


def test_invalid_utf8_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_bytes(b"\xff\xfe\x00bad")
    assert _by_path(tmp_path)["AGENTS.md"] == "not valid UTF-8"


def test_invalid_yaml_fails_closed(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/x.yml", "on: [push\n")
    assert _by_path(tmp_path)[".github/workflows/x.yml"].startswith("invalid YAML")


def test_duplicate_keys_are_refused() -> None:
    with pytest.raises(AiLintParseError, match="duplicate key 'on'"):
        parse_yaml_tree("on: push\non: pull_request_target\n")


def test_alias_bomb_hits_node_budget() -> None:
    lines = ["a: &a [x, x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 9):
        prev = chr(ord("a") + i - 1)
        cur = chr(ord("a") + i)
        lines.append(f"{cur}: &{cur} [*{prev}, *{prev}, *{prev}, *{prev}, *{prev}, *{prev}, *{prev}, *{prev}]")
    with pytest.raises(AiLintParseError, match="alias bomb"):
        parse_yaml_tree("\n".join(lines) + "\n")


def test_line_numbers_are_preserved() -> None:
    tree = parse_yaml_tree("name: x\non:\n  pull_request_target:\n")
    assert tree is not None
    assert [(e.key, e.line) for e in tree.entries] == [("name", 1), ("on", 2)]


def test_unanalysed_configs_are_listed_once_per_location(tmp_path: Path) -> None:
    _write(tmp_path, ".mcp.json", "{}")
    _write(tmp_path, ".claude-plugin/plugin.json", "{}")
    _write(tmp_path, ".claude-plugin/hooks/hooks.json", "{}")
    assert FileAgentSource().collect(str(tmp_path)).unanalysed == (".claude-plugin/", ".mcp.json")


def test_node_modules_and_git_are_pruned(tmp_path: Path) -> None:
    _write(tmp_path, "node_modules/pkg/AGENTS.md", "x\n")
    _write(tmp_path, ".git/AGENTS.md", "x\n")
    assert _by_path(tmp_path) == {}


def test_deeply_nested_yaml_fails_closed_instead_of_crashing() -> None:
    with pytest.raises(AiLintParseError):
        parse_yaml_tree("a: " + "[" * 20000 + "]" * 20000 + "\n")


def test_unlistable_directory_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    _write(tmp_path, ".github/workflows/ci.yml", WF)
    real_scandir = os.scandir

    def deny(path):
        if Path(str(path)) == wf_dir:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", deny)
    assert _by_path(tmp_path) == {".github/workflows": "directory could not be listed"}
