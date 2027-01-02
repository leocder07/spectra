"""Reading the commit of a checkout, on real git repositories."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from spectra.entities.models import Codebase
from spectra.entities.scan_record import CommitState
from spectra.infrastructure.git_adapter import GitAdapter
from spectra.infrastructure.git_commit import check_reads, git_names, read_commit_state

if TYPE_CHECKING:
    from pathlib import Path


def _git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    command = ["git", *identity, *args]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, check=True)  # noqa: S603
    return result.stdout.strip()


def _commit_all(root: Path) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    return _git(root, "rev-parse", "HEAD")


def _codebase(root: Path, *files: str) -> Codebase:
    return Codebase(repo_url=str(root), repo_name="r", local_path=str(root), file_tree=files)


def _read(root: Path, *files: str) -> CommitState:
    return read_commit_state(_codebase(root, *files))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    _git(root, "init", "-q")
    (root / "src" / "café.py").write_bytes(b"x = 1\n")
    (root / "b.txt").write_bytes(b"one\ntwo\n")
    _commit_all(root)
    return root


_ALL = ("b.txt", "src/café.py")


def test_clean_checkout_matches_its_commit(repo: Path) -> None:
    assert _read(repo, *_ALL) == CommitState(commit=_git(repo, "rev-parse", "HEAD"), files_match_commit=True)


def test_file_left_out_of_the_scan_is_still_a_match(repo: Path) -> None:
    assert _read(repo, "b.txt").files_match_commit is True


def test_windows_line_endings_are_a_match(repo: Path) -> None:
    (repo / "b.txt").write_bytes(b"one\r\ntwo\r\n")
    assert _read(repo, *_ALL).files_match_commit is True


def test_edited_file_is_not_a_match(repo: Path) -> None:
    (repo / "b.txt").write_bytes(b"three\n")
    state = _read(repo, *_ALL)
    assert state.commit is not None
    assert state.files_match_commit is False


def test_uncommitted_file_is_not_a_match(repo: Path) -> None:
    (repo / "new.py").write_bytes(b"y = 2\n")
    assert _read(repo, *_ALL, "new.py").files_match_commit is False


def test_deleted_file_is_not_a_match(repo: Path) -> None:
    (repo / "b.txt").unlink()
    assert _read(repo, "src/café.py").files_match_commit is False


def test_filtered_content_is_unknown(repo: Path) -> None:
    (repo / ".gitattributes").write_bytes(b"*.txt filter=lfs\n")
    commit = _commit_all(repo)
    (repo / "b.txt").write_bytes(b"real content, stored as a pointer\n")
    assert _read(repo, *_ALL) == CommitState(commit=commit, files_match_commit=None)


def test_repo_without_commits_has_no_commit(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    assert _read(tmp_path) == CommitState()


def test_folder_that_is_not_a_repo_has_no_commit(tmp_path: Path) -> None:
    assert _read(tmp_path) == CommitState()


def test_git_hook_variables_do_not_point_at_another_repo(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    expected = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert _read(repo, *_ALL).commit == expected


def test_programs_in_the_repo_config_do_not_run(repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (repo / ".gitattributes").write_bytes(b"*.txt filter=evil\n")
    _commit_all(repo)
    _git(repo, "config", "filter.evil.clean", f"touch {marker}; cat")
    _git(repo, "config", "core.fsmonitor", f"touch {marker}")
    (repo / "b.txt").write_bytes(b"changed\n")
    _read(repo, *_ALL)
    assert not marker.exists()


@pytest.mark.parametrize(
    ("text", "match"),
    [("one\ntwo\n", True), ("one\r\ntwo\r\n", True), ("edited while the planner ran\n", False)],
)
async def test_text_the_agents_got_decides(repo: Path, text: str, match: bool) -> None:
    state = _read(repo, *_ALL)
    (repo / "b.txt").write_bytes(text.encode())
    git = GitAdapter()
    await git.read_file(str(repo), "b.txt")
    (repo / "b.txt").write_bytes(b"one\ntwo\n")  # put back before the end
    assert check_reads(_codebase(repo, *_ALL), state, git.files_read).files_match_commit is match


@pytest.mark.parametrize("known", [False, None])
def test_matching_text_does_not_upgrade_the_answer(repo: Path, known: bool | None) -> None:
    state = CommitState(commit=_git(repo, "rev-parse", "HEAD"), files_match_commit=known)
    assert check_reads(_codebase(repo), state, [("b.txt", git_names(b"one\ntwo\n"))]) == state


def test_text_that_cannot_be_compared_is_unknown(repo: Path) -> None:
    state = CommitState(commit="0" * 40, files_match_commit=True)
    assert check_reads(_codebase(repo), state, [("b.txt", git_names(b"one\n"))]).files_match_commit is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
@pytest.mark.parametrize("name", ["b.txt", ".gitattributes"])
def test_pipe_in_place_of_a_file_does_not_hang(repo: Path, name: str) -> None:
    (repo / ".gitattributes").write_bytes(b"*.py text\n")
    _commit_all(repo)
    (repo / "src" / "café.py").write_bytes(b"x = 2\n")
    (repo / name).unlink()
    os.mkfifo(repo / name)
    assert _read(repo, "src/café.py", "b.txt").files_match_commit is not True


def test_link_in_place_of_a_file_is_not_followed(repo: Path) -> None:
    (repo / "b.txt").rename(repo / "moved.txt")
    (repo / "b.txt").symlink_to("moved.txt")
    assert _read(repo, *_ALL).files_match_commit is not True


def test_repo_with_sha256_names_matches(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "--object-format=sha256")
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    commit = _commit_all(tmp_path)
    assert _read(tmp_path, "a.py") == CommitState(commit=commit, files_match_commit=True)
