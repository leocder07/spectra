"""Reads which commit a checkout is at, and whether the scanned files match it.

``git status`` is avoided on purpose: it can run filter programs named in the
checkout's own config. The two commands used here only read stored objects.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from spectra.entities.scan_record import CommitState
from spectra.infrastructure.config_reader import read_repo_bytes

if TYPE_CHECKING:
    from collections.abc import Iterable

    from spectra.entities.models import Codebase

_LOG = logging.getLogger("spectra.git")
_GIT_TIMEOUT = 30
_MAX_FILE_BYTES = 100 * 1024 * 1024  # the largest file GitHub accepts
_FILE_MODES = frozenset({b"100644", b"100755"})
_SUBMODULE_MODE = b"160000"


@runtime_checkable
class _KeepsTexts(Protocol):
    """A file reader that remembers which text it returned for which path."""

    @property
    def texts_read(self) -> frozenset[tuple[str, str]]: ...


def texts_given_by(reader: object) -> frozenset[tuple[str, str]]:
    """Return the texts ``reader`` handed out, or none when it does not keep them."""
    return reader.texts_read if isinstance(reader, _KeepsTexts) else frozenset()


def read_commit_state(codebase: Codebase) -> CommitState:
    """Return the checked-out commit and whether the scanned files match it.

    Never raises: a scan must not fail because its record is incomplete.
    """
    root = Path(codebase.local_path)
    commit: str | None = None
    try:
        commit = _run_git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
        return CommitState(commit=commit, files_match_commit=_files_match(root, commit, codebase.file_tree))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _LOG.debug("Commit not fully read: %s", type(exc).__name__)
        return CommitState(commit=commit)


def check_texts(codebase: Codebase, state: CommitState, texts: Iterable[tuple[str, str]]) -> CommitState:
    """Return ``state`` after comparing the text the agents got with the commit.

    ``read_commit_state`` looks at the disk once, and a file can change between
    that look and the read that feeds a prompt. ``texts`` holds ``(path, text)``
    for each of those reads. Never raises.
    """
    if state.commit is None or not state.files_match_commit:
        return state
    try:
        blobs, _ = _committed_files(Path(codebase.local_path), state.commit)
        match = all(_has_content(text.encode("utf-8"), blobs.get(path)) for path, text in texts)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _LOG.debug("Scanned text not compared: %s", type(exc).__name__)
        return state.model_copy(update={"files_match_commit": None})
    return state.model_copy(update={"files_match_commit": match})


def _run_git(root: Path, *args: str) -> bytes:
    """Run a read-only git command on ``root``.

    Inherited ``GIT_*`` variables are dropped: inside a git hook they point at
    another repository.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {"GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"}
    command = ["git", "--git-dir", str(root / ".git"), *args]
    result = subprocess.run(  # noqa: S603 — fixed commands, no shell
        command, cwd=root, env=env, capture_output=True, timeout=_GIT_TIMEOUT, check=True
    )
    return result.stdout


def _files_match(root: Path, commit: str, scanned: tuple[str, ...]) -> bool | None:
    """Compare the scanned files with the ones stored in ``commit``."""
    blobs, has_submodules = _committed_files(root, commit)
    missing = any(not os.path.lexists(root / path) for path in blobs)
    if not missing and all(_is_committed(root, path, blobs.get(path)) for path in scanned):
        return True
    # Git stores filtered files (such as LFS) and submodules in another form,
    # so a difference proves nothing there.
    return None if has_submodules or _uses_filters(root, blobs) else False


def _committed_files(root: Path, commit: str) -> tuple[dict[str, str], bool]:
    """Return ``path -> blob hash`` for ``commit``, and whether it has submodules."""
    blobs: dict[str, str] = {}
    has_submodules = False
    for entry in _run_git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
        if not entry:
            continue
        meta, _, path = entry.partition(b"\t")
        mode, _, blob = meta.split(b" ")
        has_submodules = has_submodules or mode == _SUBMODULE_MODE
        if mode in _FILE_MODES:
            blobs[str(Path(os.fsdecode(path)))] = blob.decode("ascii")
    return blobs, has_submodules


def _is_committed(root: Path, path: str, blob: str | None) -> bool:
    """Return whether the file on disk has the content of ``blob``."""
    return blob is not None and _has_content(read_repo_bytes(root, Path(path), _MAX_FILE_BYTES), blob)


def _has_content(data: bytes, blob: str | None) -> bool:
    """Return whether ``data`` is the content git stored as ``blob``."""
    if blob is None:
        return False
    # Git may check text out with Windows line endings and store it without.
    return blob in (_blob_hash(data, len(blob)), _blob_hash(data.replace(b"\r\n", b"\n"), len(blob)))


def _blob_hash(data: bytes, length: int) -> str:
    """Hash ``data`` the way git names a file: SHA-1, or SHA-256 in newer repos."""
    content = b"blob %d\0" % len(data) + data
    if length == hashlib.sha256().digest_size * 2:
        return hashlib.sha256(content).hexdigest()
    return hashlib.sha1(content, usedforsecurity=False).hexdigest()


def _uses_filters(root: Path, blobs: dict[str, str]) -> bool:
    """Return whether a ``.gitattributes`` file changes how content is stored."""
    names = [Path(path) for path in blobs if Path(path).name == ".gitattributes" and os.path.lexists(root / path)]
    rules = b"\n".join(read_repo_bytes(root, name, _MAX_FILE_BYTES) for name in names)
    return any(word in rules for word in (b"filter=", b"ident", b"working-tree-encoding="))


__all__ = ["check_texts", "read_commit_state", "texts_given_by"]
