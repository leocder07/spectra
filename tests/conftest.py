"""Shared test fixtures for the Spectra test suite."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock

import pytest
import tiktoken

from spectra.entities.enums import AgentRole, Dimension
from spectra.entities.models import (
    AgentOutput,
    DimensionScore,
    FileLocation,
    Finding,
    ScoreCard,
    score_to_grade,
)
from spectra.infrastructure import first_run_lock, tiktoken_adapter


def _tiktoken_data_available() -> bool:
    """True when the real ``cl100k_base`` BPE file can be loaded.

    tiktoken downloads encodings from openaipublic.blob.core.windows.net on
    first use and caches them on disk. Offline or behind a restrictive proxy
    that download fails, so the suite falls back to a byte-level encoder.
    """
    try:
        tiktoken.get_encoding("cl100k_base")
    except Exception:  # any load failure means "offline"
        return False
    return True


TIKTOKEN_DATA_AVAILABLE = _tiktoken_data_available()

requires_tiktoken_data = pytest.mark.skipif(
    not TIKTOKEN_DATA_AVAILABLE,
    reason="needs the real cl100k_base encoding (network on first use)",
)


def _byte_level_encoding(name: str) -> tiktoken.Encoding:
    """A real tiktoken Encoding with one token per byte and no merges."""
    return tiktoken.Encoding(
        name=f"offline-{name}",
        pat_str=r"\S+|\s+",
        mergeable_ranks={bytes([i]): i for i in range(256)},
        special_tokens={},
    )


@pytest.fixture(autouse=True)
def _own_first_run_lock(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the lock file of tests that create a key out of the user's own cache folder."""
    folder = tmp_path_factory.getbasetemp() / "first-run"
    monkeypatch.setattr(first_run_lock, "default_cache_path", lambda: folder / "cache.db")


@pytest.fixture(autouse=True)
def _offline_tiktoken(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep the suite hermetic when the tiktoken encoding can't be fetched.

    With network access (CI) this does nothing. Offline, ``tiktoken.get_encoding``
    returns a cached byte-level encoder per name, so code paths that only need
    *a* token counter still run. Tests that assert exact cl100k token counts
    use ``requires_tiktoken_data``.
    """
    if TIKTOKEN_DATA_AVAILABLE:
        yield
        return
    cache: dict[str, tiktoken.Encoding] = {}

    def fake_get_encoding(name: str) -> tiktoken.Encoding:
        return cache.setdefault(name, _byte_level_encoding(name))

    monkeypatch.setattr(tiktoken, "get_encoding", fake_get_encoding)
    tiktoken_adapter.get_encoder.cache_clear()
    yield
    tiktoken_adapter.get_encoder.cache_clear()


@pytest.fixture
def mock_llm_gateway() -> AsyncMock:
    """Mock LLMGateway that returns predefined agent outputs."""
    gateway = AsyncMock()
    gateway.analyze.return_value = '{"findings": [], "dimension_score": 75}'
    return gateway


@pytest.fixture
def mock_git_port() -> AsyncMock:
    """Mock GitPort that returns a test file tree."""
    port = AsyncMock()
    port.clone.return_value = None
    port.get_file_tree.return_value = ["src/main.py", "README.md"]
    port.read_file.return_value = "# test content"
    return port


@pytest.fixture
def mock_token_port() -> AsyncMock:
    """Mock TokenPort for token counting."""
    port = AsyncMock()
    port.count.return_value = 100
    port.fits_budget.return_value = True
    return port


@pytest.fixture
def sample_file_location() -> FileLocation:
    """A sample FileLocation value object."""
    return FileLocation(file_path="src/main.py", line_start=10, line_end=20)


@pytest.fixture
def sample_finding() -> Finding:
    """A sample Finding for testing."""
    return Finding(
        id="TEST-001",
        dimension="security",
        severity="high",
        title="Test finding",
        description="Test description",
        location=FileLocation(file_path="src/main.py", line_start=10),
        recommendation="Fix this",
        agent_role="security",
        confidence=0.9,
    )


@pytest.fixture
def sample_finding_factory():
    """Factory to create Finding instances with overrides."""

    def _create(
        *,
        id: str = "TEST-001",  # noqa: A002
        dimension: Dimension = "security",
        severity: str = "high",
        title: str = "Test finding",
        description: str = "Test description",
        file_path: str = "src/main.py",
        line_start: int = 10,
        recommendation: str = "Fix this",
        agent_role: AgentRole = "security",
        confidence: float = 0.9,
    ) -> Finding:
        return Finding(
            id=id,
            dimension=dimension,
            severity=severity,
            title=title,
            description=description,
            location=FileLocation(file_path=file_path, line_start=line_start),
            recommendation=recommendation,
            agent_role=agent_role,
            confidence=confidence,
        )

    return _create


@pytest.fixture
def make_agent():
    """Factory to create mock AnalysisAgent instances for pipeline tests."""

    def _create(
        role: AgentRole,
        findings: tuple[Finding, ...] = (),
        error: Exception | None = None,
    ) -> AsyncMock:
        agent = AsyncMock()
        agent.role = role
        if error:
            agent.run.side_effect = error
        else:
            agent.run.return_value = AgentOutput(
                agent_role=role,
                findings=findings,
                tokens_used=500,
                duration_seconds=1.0,
                raw_response="{}",
            )
        return agent

    return _create


@pytest.fixture
def make_finding():
    """Factory for Finding instances in pipeline/integration tests."""

    def _create(
        dim: str = "security",
        sev: str = "high",
        line: int = 10,
    ) -> Finding:
        role_map = {
            "architecture": "architecture",
            "security": "security",
            "quality": "quality",
            "documentation": "documentation",
            "maintainability": "dependency",
            "performance": "performance",
        }
        return Finding(
            id=f"F-{dim}-{line}",
            dimension=dim,
            severity=sev,
            title=f"{sev} {dim} finding",
            description="Test",
            location=FileLocation(file_path="src/main.py", line_start=line),
            recommendation="Fix",
            agent_role=role_map.get(dim, "architecture"),
            confidence=0.8,
        )

    return _create


@pytest.fixture
def sample_scorecard() -> ScoreCard:
    """A sample ScoreCard with all 6 dimensions."""
    dimensions = (
        DimensionScore(dimension="architecture", score=85.0, grade=score_to_grade(85.0), findings_count=3, weight=0.25),
        DimensionScore(dimension="security", score=90.0, grade=score_to_grade(90.0), findings_count=2, weight=0.25),
        DimensionScore(dimension="quality", score=78.0, grade=score_to_grade(78.0), findings_count=5, weight=0.20),
        DimensionScore(
            dimension="documentation", score=70.0, grade=score_to_grade(70.0), findings_count=4, weight=0.10
        ),
        DimensionScore(
            dimension="maintainability", score=82.0, grade=score_to_grade(82.0), findings_count=3, weight=0.10
        ),
        DimensionScore(dimension="performance", score=88.0, grade=score_to_grade(88.0), findings_count=1, weight=0.10),
    )
    overall = sum(d.score * d.weight for d in dimensions)
    return ScoreCard(
        overall_score=overall,
        overall_grade=score_to_grade(overall),
        dimensions=dimensions,
        total_findings=18,
    )


@pytest.fixture
def sample_scorecard_factory():
    """Factory to create ScoreCard instances with custom dimension scores."""

    def _create(
        *,
        arch: float = 85.0,
        sec: float = 90.0,
        qual: float = 78.0,
        doc: float = 70.0,
        maint: float = 82.0,
        perf: float = 88.0,
    ) -> ScoreCard:
        dims = (
            DimensionScore(
                dimension="architecture", score=arch, grade=score_to_grade(arch), findings_count=3, weight=0.25
            ),
            DimensionScore(dimension="security", score=sec, grade=score_to_grade(sec), findings_count=2, weight=0.25),
            DimensionScore(dimension="quality", score=qual, grade=score_to_grade(qual), findings_count=5, weight=0.20),
            DimensionScore(
                dimension="documentation", score=doc, grade=score_to_grade(doc), findings_count=4, weight=0.10
            ),
            DimensionScore(
                dimension="maintainability", score=maint, grade=score_to_grade(maint), findings_count=3, weight=0.10
            ),
            DimensionScore(
                dimension="performance", score=perf, grade=score_to_grade(perf), findings_count=1, weight=0.10
            ),
        )
        overall = sum(d.score * d.weight for d in dims)
        return ScoreCard(
            overall_score=overall,
            overall_grade=score_to_grade(overall),
            dimensions=dims,
            total_findings=18,
        )

    return _create
