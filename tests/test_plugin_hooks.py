"""The plugin's edit hooks read the proposed text and block with exit code 2."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_HOOKS = json.loads((_ROOT / ".claude-plugin/hooks/hooks.json").read_text())["hooks"]["PreToolUse"][0]["hooks"]
_IGNORE = "x = 1  # type: " + "ignore"


@pytest.mark.parametrize(
    ("path", "edit", "codes"),
    [
        ("src/spectra/entities/a.py", {"content": "from spectra.adapters.x import y"}, [2, 0]),
        ("src/spectra/use_cases/a.py", {"new_string": "import spectra.infrastructure.x"}, [2, 0]),
        ("src/spectra/use_cases/a.py", {"new_string": "from spectra.entities.x import y"}, [0, 0]),
        ("src/spectra/entities/a.py", {"content": "def f(x: Any) -> None: ..."}, [0, 2]),
        ("src/spectra/entities/a.py", {"content": "x: dict[str, Any] = {}"}, [0, 2]),
        ("src/spectra/entities/a.py", {"new_string": _IGNORE}, [0, 2]),
        ("tests/a.py", {"content": "from typing import Any"}, [0, 0]),
    ],
)
def test_edit_hooks(path: str, edit: dict[str, str], codes: list[int]) -> None:
    assert _run_hooks(f"/repo/{path}", edit) == codes


def _run_hooks(path: str, edit: dict[str, object]) -> list[int]:
    event = json.dumps({"tool_input": {"file_path": path, **edit}})
    runs = [
        subprocess.run(["bash", "-c", h["command"]], input=event, text=True, cwd=_ROOT, check=False)  # noqa: S603, S607
        for h in _HOOKS
    ]
    return [r.returncode for r in runs]


@pytest.mark.parametrize(
    ("edit", "codes"),
    [
        ({"old_string": "entities", "new_string": "infrastructure"}, [2, 0]),
        ({"old_string": "entities", "new_string": "use_cases"}, [0, 0]),
        ({"old_string": "str", "new_string": "Any"}, [0, 0]),
        ({"old_string": "str", "new_string": "Any", "replace_all": True}, [0, 2]),
        ({"old_string": ": str", "new_string": ": Any"}, [0, 2]),
        ({"old_string": "not there", "new_string": "x"}, [0, 0]),
    ],
)
def test_edit_hooks_check_the_whole_changed_line(tmp_path: Path, edit: dict[str, object], codes: list[int]) -> None:
    """The edit replaces part of a line. The ``Any`` that is there already does not block it."""
    file = tmp_path / "src/spectra/use_cases/a.py"
    file.parent.mkdir(parents=True)
    file.write_text("# str\nfrom spectra.entities import x\nold: Any = 1\nname: str = x\n")
    assert _run_hooks(str(file), edit) == codes
