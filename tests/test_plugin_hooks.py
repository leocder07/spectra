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
    event = json.dumps({"tool_input": {"file_path": f"/repo/{path}", **edit}})
    runs = [
        subprocess.run(["bash", "-c", h["command"]], input=event, text=True, cwd=_ROOT, check=False)  # noqa: S603, S607
        for h in _HOOKS
    ]
    assert [r.returncode for r in runs] == codes
