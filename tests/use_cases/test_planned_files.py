"""Files the plan names reach the specialists, inside the same limits."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from spectra.entities.errors import AgentError
from spectra.entities.models import AgentOutput, AnalysisRequest, Codebase, Policy
from spectra.use_cases.analyze_repository import (
    PipelineContext,
    _abort_if_nothing_counts,
    _AnalysisResult,
    _PipelineState,
    _resolve_source_files,
    build_batch_prompts,
)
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
    full = {f"r{i}.py": "x" * 60_000 for i in range(3)}
    assert list(add_planned_files(full, {"p.py": "x" * 30_000})) == ["r0.py", "r1.py", "p.py"]


def test_loaded_files_the_plan_asked_for_are_kept() -> None:
    ranked = {f"r{i}.py": "x" for i in range(MAX_HEURISTIC_FILES)}
    merged = add_planned_files(ranked, {"new.py": "x", "r19.py": "x"})
    assert {"r19.py", "new.py"} <= set(merged)
    assert "r18.py" not in merged


def test_a_token_counter_decides_what_fits() -> None:
    ranked = {"a.py": "x" * 50, "b.py": "x" * 50}
    merged = add_planned_files(ranked, {"p.py": "x" * 10}, lambda text: len(text) * 1000)
    assert list(merged) == ["a.py", "p.py"]


def test_new_files_give_way_when_every_loaded_file_was_asked_for() -> None:
    ranked = {"a.py": "x" * 60, "b.py": "x" * 40}
    assert add_planned_files(ranked, ranked | {"p.py": "x"}, lambda text: len(text) * 1000) == ranked


def test_no_grade_when_the_only_weighted_agent_failed() -> None:
    weights = {"architecture": 0, "quality": 0, "documentation": 0, "maintainability": 0, "performance": 0}
    _abort_if_nothing_counts(_AnalysisResult([], ["quality"], False, []), weights)
    with pytest.raises(AgentError, match="no grade"):
        _abort_if_nothing_counts(_AnalysisResult([], ["security"], False, []), weights)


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
    areas = [
        {"agent": "security", "files": ["main.py", "auth/tokens.py", "../secret"]},
        {"agent": "quality", "files": ["main.py"]},
    ]
    plan = {"focus_areas": areas}
    state = _PipelineState(source_files={"main.py": "preloaded"})
    ctx = PipelineContext(
        request=AnalysisRequest(repo_url="https://github.com/o/r"),
        codebase=Codebase(repo_name="r", repo_url="https://github.com/o/r", local_path="/w", file_tree=tree),
        meta_prompter=None,
        specialists=(SimpleNamespace(role="security"), SimpleNamespace(role="quality")),
        critique_agent=None,
        git_port=git,
    )
    output = AgentOutput(
        agent_role="meta_prompter", findings=(), tokens_used=0, duration_seconds=0, raw_response=json.dumps(plan)
    )
    await _resolve_source_files(ctx, output, state)
    assert git.read == ["auth/tokens.py"]
    assert state.source_files == {"main.py": "preloaded", "auth/tokens.py": "text of auth/tokens.py"}

    # Only the key of the batch that asked for the file notices when it changes.
    batches = build_batch_prompts(ctx, output, state, {"main.py": "h1", "auth/tokens.py": "h2"})
    shown = {role: "text of auth/tokens.py" in batch.prompt_text for role, (batch,) in batches.items()}
    assert shown == {"security": True, "quality": False}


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


def test_policy_rejects_weights_whose_total_is_infinite() -> None:
    # Each one is a number, but every share would become 0 and a clean repo an F.
    with pytest.raises(ValueError, match="too large to add up"):
        Policy(dimension_overrides={"architecture": 1e308, "security": 1e308})
