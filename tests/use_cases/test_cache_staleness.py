"""A cached result must never outlive the inputs that produced it.

End-to-end through ``analyze_repository`` with the real SQLite adapter and
stub agents: run once, change one input, run again, and check who was called.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from spectra.entities.enums import AgentRole
from spectra.entities.models import (
    AgentOutput,
    AnalysisReport,
    AnalysisRequest,
    Codebase,
    FileLocation,
    Finding,
    RepoCacheKey,
    Waiver,
)
from spectra.infrastructure.cache_adapter import SqliteCacheAdapter
from spectra.use_cases.analyze_repository import PipelineContext, analyze_repository
from spectra.use_cases.repo_identity import repo_identity, resolve_repo_identity
from spectra.use_cases.resolve_agent_configs import resolve_agent_configs

_SPECIALISTS: tuple[AgentRole, ...] = (
    "architecture",
    "security",
    "quality",
    "documentation",
    "dependency",
    "performance",
)
_PLAN_AB = (
    '{"focus_areas": [{"agent": "security", "files": ["src/a.py"]}, {"agent": "security", "files": ["src/b.py"]}]}'
)
_NO_PLAN = '{"focus_areas": []}'


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[SqliteCacheAdapter]:
    adapter = SqliteCacheAdapter(db_path=tmp_path / "cache.db")
    adapter.bind_run_context("bound-models", "prompts", "v1", "0.0.0")
    yield adapter
    adapter.close()


def _key_factory(signature: str) -> RepoCacheKey:
    return RepoCacheKey(
        repo_signature=signature,
        spectra_version="0.0.0",
        model_versions="bound-models",
        prompt_versions="prompts",
        schema_version="v1",
    )


def _finding(path: str) -> Finding:
    return Finding(
        id=f"sec-{path}",
        dimension="security",
        severity="high",
        title=f"Issue in {path}",
        description="d",
        location=FileLocation(file_path=path, line_start=1),
        recommendation="r",
        agent_role="security",
        confidence=0.9,
    )


@dataclass
class _Repo:
    """In-memory repo plus stub agents whose security findings we control."""

    cache: SqliteCacheAdapter
    files: dict[str, str] = field(default_factory=lambda: {"src/a.py": "a1", "src/b.py": "b1"})
    plan: str = _PLAN_AB
    security_paths: tuple[str, ...] = ()
    calls: list[str] = field(default_factory=list)
    during_plan: Callable[[], None] | None = None

    def _agent(self, role: AgentRole) -> AsyncMock:
        async def _run(_prompt: str) -> AgentOutput:
            self.calls.append(role)
            if role == "meta_prompter" and self.during_plan is not None:
                self.during_plan()
            paths = self.security_paths if role == "security" else ()
            return AgentOutput(
                agent_role=role,
                findings=tuple(_finding(p) for p in paths),
                tokens_used=1,
                duration_seconds=0.0,
                raw_response=self.plan if role == "meta_prompter" else "{}",
            )

        agent = AsyncMock()
        agent.role = role
        agent.run.side_effect = _run
        return agent

    async def _read(self, _root: str, path: str) -> str:
        return self.files[path]

    def context(self, *, quick: bool = False, overrides: dict[str, object] | None = None) -> PipelineContext:
        git = AsyncMock()
        git.read_file.side_effect = self._read
        return PipelineContext(
            request=AnalysisRequest(repo_url="https://github.com/t/r", quick=quick),
            codebase=Codebase(
                repo_url="https://github.com/t/r",
                repo_name="r",
                local_path="/repo",
                file_tree=tuple(sorted(self.files)),
            ),
            meta_prompter=self._agent("meta_prompter"),
            specialists=[self._agent(r) for r in _SPECIALISTS],
            git_port=git,
            cache_port=self.cache,
            cache_key_factory=_key_factory,
            agent_configs=resolve_agent_configs(overrides or {}),
        )

    async def scan(self, ctx: PipelineContext | None = None) -> AnalysisReport:
        self.calls.clear()
        return await analyze_repository(ctx or self.context())


@pytest.fixture
def repo(cache: SqliteCacheAdapter) -> _Repo:
    return _Repo(cache=cache)


def _paths(report: AnalysisReport) -> list[str]:
    return sorted(f.location.file_path for f in report.findings)


def _waiver(finding_signature: str) -> Waiver:
    now = datetime.now(tz=UTC)
    return Waiver(
        repo_signature="r",
        finding_signature=finding_signature,
        reason="accepted for this test",
        waived_by="T",
        waived_at=now,
        expires_at=now + timedelta(days=1),
    )


class TestFullReportCache:
    async def test_unchanged_repo_is_served_from_cache(self, repo: _Repo) -> None:
        first = await repo.scan()
        second = await repo.scan()
        assert repo.calls == []
        assert second == first

    async def test_edited_file_misses(self, repo: _Repo) -> None:
        await repo.scan()
        repo.files["src/a.py"] = "a2"
        await repo.scan()
        assert "meta_prompter" in repo.calls

    async def test_quick_report_never_serves_a_full_run(self, repo: _Repo) -> None:
        quick = await repo.scan(repo.context(quick=True))
        full = await repo.scan(repo.context(quick=False))
        assert quick.validation_status == "non-validated:quick-mode"
        assert full.validation_status != "non-validated:quick-mode"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"global_model": "claude-haiku-4-5"},
            {"global_effort": "low"},
            {"models": {"security": "claude-sonnet-4-6"}},
            {"efforts": {"critique": "low"}},
            {"efforts": {"meta_prompter": "high"}},
        ],
    )
    async def test_changed_model_or_effort_misses(self, repo: _Repo, overrides: dict[str, object]) -> None:
        await repo.scan()
        await repo.scan(repo.context(overrides=overrides))
        assert "meta_prompter" in repo.calls

    async def test_changed_waivers_miss(self, repo: _Repo) -> None:
        await repo.scan(replace(repo.context(), waivers=(_waiver("f1"),)))
        await repo.scan(replace(repo.context(), expired_waivers=(_waiver("f1"),)))
        assert "meta_prompter" in repo.calls

    async def test_edit_during_a_run_is_not_cached_as_the_new_content(self, repo: _Repo) -> None:
        repo.during_plan = lambda: repo.files.update({"src/a.py": "edited mid-run"})
        await repo.scan()
        repo.during_plan = None
        await repo.scan()
        assert "meta_prompter" in repo.calls

    async def test_edit_after_sources_were_read_is_not_cached_as_the_new_content(self, repo: _Repo) -> None:
        ctx = replace(repo.context(), source_files=dict(repo.files))
        repo.files["src/a.py"] = "saved after ingest"
        await repo.scan(ctx)
        await repo.scan(replace(repo.context(), source_files=dict(repo.files)))
        assert "meta_prompter" in repo.calls
        assert repo.calls.count("security") == 1

    async def test_clear_by_url_removes_every_report_of_the_repo(self, repo: _Repo) -> None:
        await repo.scan()
        repo.files["src/c.py"] = "c1"
        await repo.scan()

        assert repo.cache.clear_by_repo(repo_identity("https://github.com/t/other")) == 0
        assert repo.cache.clear_by_repo(repo_identity("https://github.com/t/r")) == 2

    async def test_a_repo_with_the_same_files_gets_its_own_report(self, repo: _Repo) -> None:
        await repo.scan()
        ctx = repo.context()
        fork = "https://github.com/someone/fork"
        report = await repo.scan(
            replace(
                ctx,
                request=AnalysisRequest(repo_url=fork, quick=False),
                codebase=ctx.codebase.model_copy(update={"repo_url": fork, "repo_name": "fork"}),
            )
        )

        assert (report.repo_url, report.repo_name) == (fork, "fork")


class TestBatchCache:
    async def test_only_the_edited_batch_reruns(self, repo: _Repo) -> None:
        await repo.scan()
        repo.files["src/a.py"] = "a2"
        await repo.scan()
        assert repo.calls.count("security") == 1

    async def test_fixed_finding_does_not_return_from_a_sibling_batch(self, repo: _Repo) -> None:
        repo.security_paths = ("src/a.py", "src/b.py")
        assert _paths(await repo.scan()) == ["src/a.py", "src/b.py"]
        repo.files["src/a.py"] = "fixed"
        repo.security_paths = ()
        assert _paths(await repo.scan()) == ["src/b.py"]

    async def test_edited_readme_reruns_documentation_only(self, repo: _Repo) -> None:
        roles = ("documentation", "security")
        repo.plan = json.dumps({"focus_areas": [{"agent": r, "files": ["src/a.py"]} for r in roles]})
        repo.files["README.md"] = "r1"
        await repo.scan(replace(repo.context(), source_files=dict(repo.files)))
        repo.files["README.md"] = "r2"
        await repo.scan(replace(repo.context(), source_files=dict(repo.files)))
        assert "documentation" in repo.calls
        assert "security" not in repo.calls

    async def test_edited_deploy_script_reruns_a_role_whose_area_leaves_it_out(self, repo: _Repo) -> None:
        repo.plan = json.dumps({"focus_areas": [{"agent": "security", "files": ["src/a.py"]}]})
        repo.files["deploy.sh"] = "d1"
        await repo.scan(replace(repo.context(), source_files=dict(repo.files)))
        repo.files["deploy.sh"] = "d2"
        await repo.scan(replace(repo.context(), source_files=dict(repo.files)))
        assert "security" in repo.calls

    async def test_finding_outside_every_batch_is_not_lost(self, repo: _Repo) -> None:
        repo.files |= {"src/c.py": "c1", "README.md": "r1"}
        repo.security_paths = ("src/c.py",)
        await repo.scan()
        repo.files["README.md"] = "r2"
        assert _paths(await repo.scan()) == ["src/c.py"]

    async def test_role_override_reruns_only_that_role(self, repo: _Repo) -> None:
        repo.plan = _PLAN_AB.replace("]}]}", ']}, {"agent": "quality", "files": ["src/a.py"]}]}')
        await repo.scan()
        await repo.scan(repo.context(overrides={"efforts": {"security": "low"}}))
        assert repo.calls.count("security") == 2
        assert "quality" not in repo.calls

    async def test_plan_without_focus_areas_does_not_share_batches_across_content(self, repo: _Repo) -> None:
        repo.plan = _NO_PLAN
        await repo.scan()
        repo.files = {"other/app.py": "x"}
        await repo.scan()
        assert repo.calls.count("security") == 1

    async def test_same_content_at_another_path_misses(self, repo: _Repo) -> None:
        await repo.scan()
        repo.files = {"lib/a.py": "a1", "src/b.py": "b1"}
        repo.plan = _PLAN_AB.replace("src/a.py", "lib/a.py")
        await repo.scan()
        assert repo.calls.count("security") == 1


class TestHistoryIdentity:
    async def test_adding_a_file_keeps_one_history_that_the_url_finds(self, repo: _Repo) -> None:
        store = AsyncMock()
        store.latest.return_value = None
        await repo.scan(replace(repo.context(), report_store=store))
        repo.files["src/c.py"] = "c1"
        await repo.scan(replace(repo.context(), report_store=store))

        stored = [call.args[0].repo_signature for call in store.store.await_args_list]
        assert stored == [resolve_repo_identity("https://github.com/t/r")] * 2
