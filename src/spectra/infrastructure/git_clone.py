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
import threading
import time
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable
    from threading import Event
    from typing import IO

_TIMEOUT_SECONDS: Final[float] = 60.0
_POLL_SECONDS: Final[float] = 0.25
# A repository may hold 100 MB of files, and git stores a packed copy of them.
_MAX_CLONE_BYTES: Final[int] = 250 * 1024 * 1024
_MAX_ERROR_CHARS: Final[int] = 2000
# More than is shown, so that a login is removed before the text is cut.
_MAX_ERROR_BYTES: Final[int] = 64 * 1024
_DRAIN_SECONDS: Final[float] = 2.0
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
        process = subprocess.Popen(  # noqa: S603 — no shell; "--" ends the options
            ["git", "clone", *_OPTIONS, "--", url, target_dir],  # noqa: S607 — git resolved on PATH
            env=_hardened_env(home),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        errors = _Tail(process.stderr)
        _wait(process, Path(target_dir), stop)
        if process.returncode != 0:
            raise CloneError(_last_words(errors.read()))
    except OSError as exc:
        raise CloneError(f"git could not start: {type(exc).__name__}") from exc
    finally:
        shutil.rmtree(home, ignore_errors=True)


class _Tail:
    """Reads a stream to its end and keeps only the last part.

    The server decides how much git prints, so the text must not pile up.
    """

    def __init__(self, stream: IO[bytes] | None) -> None:
        self._kept = b""
        self._thread = threading.Thread(target=self._drain, args=(stream,), daemon=True)
        self._thread.start()

    def _drain(self, stream: IO[bytes] | None) -> None:
        if stream is None:
            return
        with stream:
            while chunk := os.read(stream.fileno(), _MAX_ERROR_BYTES):
                self._kept = (self._kept + chunk)[-_MAX_ERROR_BYTES:]

    def read(self) -> bytes:
        """Return the kept part once the stream has ended."""
        self._thread.join(_DRAIN_SECONDS)
        return self._kept


def _wait(process: subprocess.Popen[bytes], target: Path, stop: Event) -> None:
    """Wait for git; end it when it goes over a limit."""
    check = partial(_raise_if_due, stop, time.monotonic() + _TIMEOUT_SECONDS)
    try:
        while process.poll() is None:
            stop.wait(_POLL_SECONDS)
            check()
            if _is_larger_than(target, _MAX_CLONE_BYTES, check):
                raise CloneError(f"clone is larger than {_MAX_CLONE_BYTES // (1024 * 1024)} MB")
    finally:
        _end(process)


def _raise_if_due(stop: Event, deadline: float) -> None:
    """Raise when the clone was cancelled or its time is up."""
    if stop.is_set():
        raise CloneError("clone cancelled")
    if time.monotonic() > deadline:
        raise CloneError(f"clone took longer than {_TIMEOUT_SECONDS:.0f} seconds")


def _end(process: subprocess.Popen[bytes]) -> None:
    """Stop git and the helpers it started, if they still run."""
    if process.poll() is None:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            _kill_tree(process)
    process.wait()


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    """Windows has no process groups: end git's helpers by their parent, then git."""
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # noqa: S603 — no shell; the only argument from outside is a number
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],  # noqa: S607 — part of Windows
            capture_output=True,
            timeout=_DRAIN_SECONDS,
            check=False,
        )
    process.kill()


def _is_larger_than(folder: Path, limit: int, check: Callable[[], None]) -> bool:
    """Add up file sizes until they pass ``limit``; files may vanish meanwhile.

    ``check`` runs for every file: a walk over many files can outlast the clone's time.
    """
    total = 0
    for parent, _folders, names in os.walk(folder):
        for name in names:
            check()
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
    """Return the end of git's error text on one line, without a login that was in the URL.

    Part of the text comes from the server, so nothing in it may steer the terminal.
    """
    text = " ".join(output.decode("utf-8", errors="replace").split())
    shown = "".join(char if char.isprintable() else "?" for char in text)
    return _LOGIN_IN_URL.sub("://", shown)[-_MAX_ERROR_CHARS:]


__all__ = ["CloneError", "clone_shallow"]
