"""Files the plan names reach the specialists, inside the same limits."""

from __future__ import annotations

import json

import pytest

from spectra.entities.models import AgentOutput, AnalysisRequest, Codebase, Policy
from spectra.use_cases.analyze_repository import PipelineContext, _PipelineState, _resolve_source_files
from spectra.use_cases.cache_identity import ReportInputs, report_signature
from spectra.use_cases.source_file_selection import (
    MAX_HEURISTIC_FILES,
    MAX_PLANNED_FILES,
    add_planned_files,
)


def test_planned_files_replace_the_lowest_ranked() -> None:
    ranked = {f"r{i}.py": "x" for i in range(MAX_HEURISTIC_FILES)}
    merged = add_planned_files(ranked, {"a.py": "x", "b.py": "x"})
    assert len(merged) == MAX_HEURISTIC_FILES
    assert next(iter(merged)) == "r0.py"
    assert list(merged)[-2:] == ["a.py", "b.py"]
    assert "r19.py" not in merged


def test_planned_files_keep_to_count_and_size() -> None:
    many = add_planned_files({"r.py": "x"}, {f"p{i}.py": "x" for i in range(30)})
    assert len(many) == MAX_PLANNED_FILES + 1
    merged = add_planned_files({"r.py": "x"}, {"huge.py": "x" * 200_000, "small.py": "x"})
    assert list(merged) == ["r.py", "small.py"]
    full = {f"r{i}.py": "x" * 100_000 for i in range(3)}
    assert list(add_planned_files(full, {"p.py": "x" * 1000})) == ["r0.py", "r1.py", "p.py"]


class _Git:
    def __init__(self) -> None:
        self.read: list[str] = []

    async def read_file(self, _root: str, path: str) -> str:
        self.read.append(path)
        return f"text of {path}"


@pytest.mark.asyncio
async def test_plan_adds_files_to_the_preloaded_ones() -> None:
    git = _Git()
    tree = ("main.py", "auth/tokens.py")
    plan = {"focus_areas": [{"agent": "security", "files": ["main.py", "auth/tokens.py", "../secret"]}]}
    state = _PipelineState(source_files={"main.py": "preloaded"})
    ctx = PipelineContext(
        request=AnalysisRequest(repo_url="https://github.com/o/r"),
        codebase=Codebase(repo_name="r", repo_url="https://github.com/o/r", local_path="/w", file_tree=tree),
        meta_prompter=None,
        specialists=(),
        critique_agent=None,
        git_port=git,
    )
    output = AgentOutput(
        agent_role="meta_prompter", findings=(), tokens_used=0, duration_seconds=0, raw_response=json.dumps(plan)
    )
    await _resolve_source_files(ctx, output, state)
    assert git.read == ["auth/tokens.py"]
    assert state.source_files == {"main.py": "preloaded", "auth/tokens.py": "text of auth/tokens.py"}


def test_policy_weights_are_part_of_the_report_key() -> None:
    plain = report_signature(ReportInputs(("a.py",), {}))
    assert report_signature(ReportInputs(("a.py",), {}, weights={"security": 0.5})) != plain


@pytest.mark.parametrize("weight", [float("nan"), float("inf")])
def test_policy_rejects_weights_that_are_not_numbers(weight: float) -> None:
    with pytest.raises(ValueError, match="non-negative number"):
        Policy(dimension_overrides={"security": weight})


def test_policy_rejects_all_zero_weights() -> None:
    names = ("architecture", "security", "quality", "documentation", "maintainability", "performance")
    with pytest.raises(ValueError, match="at least one"):
        Policy(dimension_overrides=dict.fromkeys(names, 0.0))
