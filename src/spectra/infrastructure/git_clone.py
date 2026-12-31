"""Run ``git clone`` with limits on its time and on the disk space it fills.

Waiting for a clone in another thread does not stop it: after a timeout, git
would go on downloading. This module owns the process, so it can end it.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from threading import Event

_TIMEOUT_SECONDS: Final[float] = 60.0
_POLL_SECONDS: Final[float] = 0.25
# A repository may hold 100 MB of files, and git stores a packed copy of them.
_MAX_CLONE_BYTES: Final[int] = 250 * 1024 * 1024
_MAX_ERROR_CHARS: Final[int] = 2000
_LOGIN_IN_URL: Final[re.Pattern[str]] = re.compile(r"://[^/@\s]+@")

_OPTIONS: Final[tuple[str, ...]] = (
    "--depth=1",
    "--config=core.hooksPath=/dev/null",
    "--config=http.sslVerify=true",
    "--config=http.followRedirects=false",
    "--no-recurse-submodules",
)


class CloneError(Exception):
    """Git failed or went over a limit."""


def clone_shallow(url: str, target_dir: str, stop: Event) -> None:
    """Clone the newest commit of ``url``; ``stop`` ends the clone early.

    Raises:
        CloneError: git failed, or the clone took too long or grew too large.
    """
    home = tempfile.mkdtemp(prefix="spectra-git-home-")
    try:
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(  # noqa: S603 — no shell; "--" ends the options
                ["git", "clone", *_OPTIONS, "--", url, target_dir],  # noqa: S607 — git resolved on PATH
                env=_hardened_env(home),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                start_new_session=True,
            )
            _wait(process, Path(target_dir), stop)
            if process.returncode != 0:
                errors.seek(0)
                raise CloneError(_last_words(errors.read()))
    except OSError as exc:
        raise CloneError(f"git could not start: {type(exc).__name__}") from exc
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _wait(process: subprocess.Popen[bytes], target: Path, stop: Event) -> None:
    """Wait for git; end it when it goes over a limit."""
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    try:
        while process.poll() is None:
            if stop.wait(_POLL_SECONDS):
                raise CloneError("clone cancelled")
            if time.monotonic() > deadline:
                raise CloneError(f"clone took longer than {_TIMEOUT_SECONDS:.0f} seconds")
            if _is_larger_than(target, _MAX_CLONE_BYTES):
                raise CloneError(f"clone is larger than {_MAX_CLONE_BYTES // (1024 * 1024)} MB")
    finally:
        _end(process)


def _end(process: subprocess.Popen[bytes]) -> None:
    """Stop git and the helpers it started, if they still run."""
    if process.poll() is None:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    process.wait()


def _is_larger_than(folder: Path, limit: int) -> bool:
    """Add up file sizes until they pass ``limit``; files may vanish meanwhile."""
    total = 0
    for parent, _folders, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(parent, name)).st_size
            except OSError:
                continue
        if total > limit:
            return True
    return False


def _hardened_env(home: str) -> dict[str, str]:
    """Return this process's environment without ways to prompt or to log in.

    ``HOME`` and ``XDG_CONFIG_HOME`` point at an empty folder, so git reads no
    ``~/.netrc``, ``~/.gitconfig`` or credential helper of the user.
    """
    return {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/true",
        "SSH_ASKPASS": "/bin/true",
        "GCM_INTERACTIVE": "Never",
        "HOME": home,
        "XDG_CONFIG_HOME": home,
    }


def _last_words(output: bytes) -> str:
    """Return the end of git's error text, without a login that was in the URL."""
    text = output.decode("utf-8", errors="replace").strip()
    return _LOGIN_IN_URL.sub("://", text)[-_MAX_ERROR_CHARS:]


__all__ = ["CloneError", "clone_shallow"]
