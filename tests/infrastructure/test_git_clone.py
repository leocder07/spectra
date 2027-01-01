"""The clone process: what git is told, and when it is stopped."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from spectra.infrastructure import git_clone
from spectra.infrastructure.git_clone import CloneError, clone_shallow


def _git(folder: Path, *args: str) -> str:
    login = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    command = ["git", *login, "-C", str(folder), *args]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout  # noqa: S603


@pytest.fixture
def fake_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Put a shell script named ``git`` first on PATH."""

    def install(script: str) -> None:
        folder = tmp_path / "bin"
        folder.mkdir()
        (folder / "git").write_text(f"#!/bin/sh\n{script}\n")
        (folder / "git").chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")

    return install


def test_only_the_newest_commit_is_cloned(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    for text in ("one", "two"):
        (source / "a.txt").write_text(text)
        _git(source, "add", "-A")
        _git(source, "commit", "-qm", text)

    clone_shallow(source.as_uri(), str(tmp_path / "out"), threading.Event())

    assert (tmp_path / "out" / "a.txt").read_text() == "two"
    assert _git(tmp_path / "out", "log", "--format=%s").split() == ["two"]


def test_git_cannot_prompt_or_use_saved_logins(tmp_path: Path, fake_git) -> None:
    fake_git(f'env > "{tmp_path}/env"; echo "$@" > "{tmp_path}/args"')

    clone_shallow("https://example.com/r", str(tmp_path / "out"), threading.Event())

    env = dict(line.split("=", 1) for line in (tmp_path / "env").read_text().splitlines() if "=" in line)
    args = (tmp_path / "args").read_text()
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ASKPASS"] == "/bin/true"
    assert env["HOME"] == env["XDG_CONFIG_HOME"] != str(Path.home())
    assert not Path(env["HOME"]).exists(), "the temporary home must be deleted"
    # Git turns TLS checks off when this key exists, whatever its value.
    assert "GIT_SSL_NO_VERIFY" not in env
    for option in ("http.sslVerify=true", "http.followRedirects=false", "core.hooksPath=/dev/null"):
        assert f"--config={option}" in args
    assert "-- https://example.com/r" in args


def test_slow_clone_is_stopped_with_its_helpers(tmp_path: Path, fake_git, monkeypatch) -> None:
    monkeypatch.setattr(git_clone, "_TIMEOUT_SECONDS", 0.3)
    fake_git(f'(sleep 2; touch "{tmp_path}/still-running") & wait')

    with pytest.raises(CloneError, match="longer than"):
        clone_shallow("https://example.com/r", str(tmp_path / "out"), threading.Event())

    time.sleep(2.2)
    assert not (tmp_path / "still-running").exists()


def test_large_clone_is_stopped(tmp_path: Path, fake_git, monkeypatch) -> None:
    monkeypatch.setattr(git_clone, "_MAX_CLONE_BYTES", 1000)
    out = tmp_path / "out"
    fake_git(f'mkdir "{out}"; head -c 5000 /dev/zero > "{out}/pack"; sleep 30')

    with pytest.raises(CloneError, match="larger than"):
        clone_shallow("https://example.com/r", str(out), threading.Event())


def test_cancelled_clone_is_stopped(tmp_path: Path, fake_git) -> None:
    fake_git("sleep 30")
    stop = threading.Event()
    stop.set()

    with pytest.raises(CloneError, match="cancelled"):
        clone_shallow("https://example.com/r", str(tmp_path / "out"), stop)


def test_error_text_hides_the_login(tmp_path: Path, fake_git) -> None:
    fake_git('echo "fatal: unable to access https://me:pw@example.com/r" >&2; exit 128')

    with pytest.raises(CloneError) as error:
        clone_shallow("https://me:pw@example.com/r", str(tmp_path / "out"), threading.Event())

    assert str(error.value) == "fatal: unable to access https://example.com/r"


def test_endless_server_messages_are_not_kept(tmp_path: Path, fake_git) -> None:
    fake_git("head -c 3000000 /dev/zero | tr '\\0' x >&2; echo ' the last words' >&2; exit 128")

    with pytest.raises(CloneError) as error:
        clone_shallow("https://example.com/r", str(tmp_path / "out"), threading.Event())

    assert str(error.value).endswith("the last words")
    assert len(str(error.value)) == git_clone._MAX_ERROR_CHARS


def test_only_the_tail_of_a_stream_is_kept(tmp_path: Path) -> None:
    (tmp_path / "log").write_bytes(b"x" * 300_000 + b"end")

    kept = git_clone._Tail((tmp_path / "log").open("rb")).read()

    assert len(kept) == git_clone._MAX_ERROR_BYTES
    assert kept.endswith(b"end")


def test_the_size_walk_stops_when_the_time_is_up(tmp_path: Path) -> None:
    for name in ("a", "b", "c"):
        (tmp_path / name).touch()
    calls = []

    def check() -> None:
        calls.append(1)
        if len(calls) == 2:
            raise CloneError("time is up")

    with pytest.raises(CloneError):
        git_clone._is_larger_than(tmp_path, 1000, check)

    assert len(calls) == 2


def test_server_text_cannot_steer_the_terminal() -> None:
    shown = git_clone._last_words(b"remote: \x1b[2Jgone\r\nfatal: \xc2\x9b31m https://me:pw@host/x\n")
    assert shown == "remote: ?[2Jgone fatal: ?31m https://host/x"


def test_windows_ends_the_helpers_too(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(git_clone.subprocess, "run", lambda command, **_: commands.append(command))
    process = MagicMock(pid=42)
    git_clone._kill_tree(process)
    assert commands == [["taskkill", "/F", "/T", "/PID", "42"]]
    process.kill.assert_called_once()
