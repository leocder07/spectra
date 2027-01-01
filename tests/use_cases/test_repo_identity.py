"""Tests for the one identity that history and the cache file a repo under."""

from __future__ import annotations

from pathlib import Path

import pytest

from spectra.use_cases.repo_identity import is_relative_source, repo_identity, resolve_repo_identity

_URL = "https://github.com/octocat/spoon-knife"


@pytest.mark.parametrize(
    "spelling",
    [
        f"{_URL}/",
        f"{_URL}.git",
        f"{_URL}.git/",
        f" {_URL} ",
        "https://GitHub.com/octocat/spoon-knife",
        "https://user:token@github.com/octocat/spoon-knife",
    ],
)
def test_spellings_of_one_url_share_an_identity(spelling: str) -> None:
    assert repo_identity(spelling) == repo_identity(_URL)


@pytest.mark.parametrize(
    "other",
    [
        "https://github.com/octocat/Spoon-Knife",
        "https://github.com/someone/spoon-knife",
        "https://gitlab.com/octocat/spoon-knife",
        "https://github.com:8443/octocat/spoon-knife",
    ],
)
def test_other_repos_get_another_identity(other: str) -> None:
    assert repo_identity(other) != repo_identity(_URL)


def test_dot_means_the_current_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    monkeypatch.chdir(first)
    in_first = repo_identity(".")
    monkeypatch.chdir(second)

    assert in_first == repo_identity(str(first)) == repo_identity(f"file://{first}")
    assert repo_identity(".") != in_first


def test_an_identity_is_returned_as_is() -> None:
    identity = repo_identity(_URL)

    assert resolve_repo_identity(identity) == identity
    assert resolve_repo_identity(_URL) == identity


@pytest.mark.parametrize(
    ("source", "relative"),
    [
        (".", True),
        ("./repo", True),
        ("repo", True),
        ("~/repo", True),
        ("file://~/repo", True),
        ("/srv/repo", False),
        (_URL, False),
        ("git@host:a/b", False),
    ],
)
def test_relative_sources(source: str, relative: bool) -> None:
    assert is_relative_source(source) is relative
