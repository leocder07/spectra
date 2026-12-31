"""Read cases and recording sets from ``golden_files/evals/``."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from evals.models import ROLES, Case, EvalError, RecordingSet, StoredResponse, Variant
from spectra.entities.enums import AgentRole

DATA_ROOT = Path(__file__).resolve().parents[1] / "golden_files" / "evals"

Responses = dict[AgentRole, StoredResponse]
_RESPONSES: TypeAdapter[Responses] = TypeAdapter(Responses)


@dataclass(frozen=True)
class Store:
    """Filesystem layout of the eval data."""

    root: Path = DATA_ROOT

    def cases(self) -> tuple[Case, ...]:
        """Load every case, ordered by directory name."""
        paths = sorted((self.root / "cases").glob("*/case.json"))
        if not paths:
            raise EvalError(f"no cases under {self.root / 'cases'}")
        return tuple(self._load_case(p) for p in paths)

    def files(self, case: Case, variant: Variant) -> dict[str, str]:
        """Return the variant's files keyed by repo-relative path."""
        base = self.root / "cases" / case.id / variant
        files = {p.relative_to(base).as_posix(): p.read_text("utf-8") for p in sorted(base.rglob("*")) if p.is_file()}
        if case.label.file not in files:
            raise EvalError(f"{case.id}/{variant}: labelled file {case.label.file} does not exist")
        return files

    def recording_set(self, name: str) -> RecordingSet:
        """Load a set's metadata."""
        return RecordingSet.model_validate_json(_read(self.root / "recordings" / name / "set.json"))

    def responses(self, name: str, case: Case, variant: Variant) -> Responses:
        """Load the eight stored responses for one run."""
        path = self.responses_path(name, case, variant)
        try:
            responses = _RESPONSES.validate_json(_read(path))
        except ValidationError as exc:
            raise EvalError(f"{path}: {exc}") from exc
        missing = [r for r in ROLES if r not in responses]
        if missing:
            raise EvalError(f"{path}: no response for {', '.join(missing)}")
        return responses

    def write_responses(self, path: Path, responses: Responses) -> None:
        """Write one run's responses in the format ``responses`` reads."""
        payload = {role: r.model_dump(exclude_defaults=True) for role, r in responses.items()}
        path.parent.mkdir(parents=True, exist_ok=True)
        write_result(path, json.dumps(payload, indent=2) + "\n")

    def responses_path(self, name: str, case: Case, variant: Variant) -> Path:
        """Path of one run's responses."""
        return self.root / "recordings" / name / case.id / f"{variant}.json"

    def baseline_path(self, name: str) -> Path:
        """Path of a set's committed result."""
        return self.root / "baselines" / f"{name}.json"

    def _load_case(self, path: Path) -> Case:
        case = Case.model_validate_json(_read(path))
        if case.id != path.parent.name:
            raise EvalError(f"{path}: id {case.id!r} does not match its directory")
        return case


def write_result(path: Path, text: str) -> None:
    """Write ``text``, but never through a link to a file somewhere else."""
    if path.is_symlink():
        raise EvalError(f"{path} is a symbolic link; remove it first")
    path.write_text(text, encoding="utf-8")


def _read(path: Path) -> str:
    try:
        return path.read_text("utf-8")
    except FileNotFoundError as exc:
        raise EvalError(f"missing file: {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise EvalError(f"cannot read {path}: {exc}") from exc
