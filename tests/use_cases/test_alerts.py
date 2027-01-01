"""What reaches a chat channel, the history store and a trace after a scan."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime

import pytest

from spectra.entities.errors import ERRORS, AgentError
from spectra.entities.models import (
    AgentOutput,
    AnalysisReport,
    AnalysisRequest,
    FileLocation,
    Finding,
    NotifierMessage,
    RepoCacheKey,
    ReportSummary,
    alert_key,
)
from spectra.infrastructure.observability import InMemoryTracerAdapter
from spectra.use_cases.alerts import alert_text, finding_message, new_critical_findings
from spectra.use_cases.analyze_repository import (
    PipelineContext,
    _coerce_line_start,
    _extract_token_allocations,
    _failure_label,
    _record_and_alert,
    analyze_repository,
)
from spectra.use_cases.digest import RepoDelta, compose_weekly_digest
from spectra.use_cases.orchestrate_agents import merge_batches
from spectra.use_cases.tracing import public_repo_label
from tests.use_cases.test_digest import _FakeStore, _summary
from tests.use_cases.test_pipeline_history_store import _build_ctx, _CapturingStore


def _finding(**changes: object) -> Finding:
    values: dict[str, object] = {
        "id": "sec-1",
        "dimension": "security",
        "severity": "critical",
        "title": "SQL injection",
        "description": "d",
        "location": FileLocation(file_path="a.py", line_start=3),
        "recommendation": "r",
        "agent_role": "security",
        "confidence": 0.9,
    }
    return Finding.model_validate(values | changes)


def _quick(ctx: PipelineContext, **changes: object) -> PipelineContext:
    request = AnalysisRequest(repo_url=ctx.request.repo_url, quick=True)
    return dataclasses.replace(ctx, request=request, **changes)


class _Notifier:
    def __init__(self) -> None:
        self.titles: list[str] = []

    async def send(self, message: NotifierMessage) -> None:
        self.titles.append(message.title)


async def _scan(store: _CapturingStore, findings: tuple[Finding, ...]) -> list[str]:
    ctx = _quick(_build_ctx(store), notifier=(notifier := _Notifier()))
    security = ctx.specialists[1]
    security.run.return_value = security.run.return_value.model_copy(update={"findings": findings})
    await analyze_repository(ctx)
    return notifier.titles


class TestCriticalAlerts:
    async def test_second_scan_alerts_only_about_the_new_finding(self) -> None:
        store = _CapturingStore()
        old = _finding(location=FileLocation(file_path="src/main.py", line_start=3))
        moved = old.model_copy(update={"location": FileLocation(file_path="src/main.py", line_start=90)})
        new = _finding(id="sec-2", title="Weak hash", location=FileLocation(file_path="src/main.py", line_start=5))

        assert len(await _scan(store, (old,))) == 1
        assert await _scan(store, (moved,)) == []
        assert [t.endswith("Weak hash") for t in await _scan(store, (moved, new))] == [True]

    async def test_second_finding_of_the_same_rule_in_a_file_is_announced(self) -> None:
        store = _CapturingStore()
        place = FileLocation(file_path="src/main.py", line_start=3)
        old = _finding(rule_id="sql-injection", location=place)
        reworded = old.model_copy(update={"title": "SQL built from input"})
        elsewhere = FileLocation(file_path="src/main.py", line_start=70)
        other = old.model_copy(update={"id": "sec-2", "title": "SQL injection in search", "location": elsewhere})

        await _scan(store, (old,))
        assert await _scan(store, (reworded,)) == []
        await _scan(store, (old,))
        assert [t.endswith("in search") for t in await _scan(store, (other, old))] == [True]

    async def test_failed_agent_does_not_make_known_findings_new(self) -> None:
        store = _CapturingStore()
        finding = _finding(location=FileLocation(file_path="src/main.py", line_start=3))
        await _scan(store, (finding,))
        ctx = _quick(_build_ctx(store), notifier=_Notifier())
        ctx.specialists[1].run.side_effect = RuntimeError("down")
        await analyze_repository(ctx)
        assert store.stored[-1].alert_keys == store.stored[0].alert_keys
        assert await _scan(store, (finding,)) == []

    def test_history_row_without_keys_counts_as_unknown(self) -> None:
        row = _summary(overall=50.0, when=datetime.now(UTC), repo_signature="r")
        assert row.alert_keys is None
        assert new_critical_findings((_finding(),), row) == (_finding(),)

    async def test_history_row_does_not_hold_the_finding_itself(self) -> None:
        store = _CapturingStore()
        await _scan(store, (_finding(location=FileLocation(file_path="src/main.py", line_start=3)),))
        saved = store.stored[0].model_dump_json()
        assert store.stored[0].alert_keys
        assert "SQL injection" not in saved
        assert "main.py" not in saved


class TestAlertText:
    def test_link_code_and_new_lines_are_neutralised(self) -> None:
        text = alert_text("ok`\n# Big [click](https://evil.example)")
        assert "](" not in text
        assert "`" not in text
        assert "\n" not in text

    def test_hostile_path_and_title_cannot_add_lines(self) -> None:
        finding = _finding(title="a\n\n# b", location=FileLocation(file_path="x`\n[y](http://z)", line_start=1))
        message = finding_message(finding, "repo\nname", None)
        assert "\n" not in message.title
        assert "\n# b" not in message.body_markdown
        assert "](" not in message.body_markdown


class TestHistory:
    async def test_cached_report_is_recorded_without_its_cost(self) -> None:
        store = _CapturingStore()
        report = await analyze_repository(_quick(_build_ctx(None)))
        report = report.model_copy(update={"total_cost_usd": 1.25})

        class _Cache:
            def compute_repo_signature(self, file_tree: tuple[str, ...]) -> str:
                return "r"

            def get_full_report(self, key: RepoCacheKey) -> AnalysisReport:
                return report

        key = RepoCacheKey(
            repo_signature="r", model_versions="m", prompt_versions="p", schema_version="s", spectra_version="v"
        )
        ctx = _quick(_build_ctx(store), cache_port=_Cache(), cache_key_factory=lambda _tree: key)
        assert (await analyze_repository(ctx)).total_cost_usd == 1.25
        assert [row.cost_usd for row in store.stored] == [0.0]

    async def test_cached_report_alerts_before_its_findings_count_as_known(self) -> None:
        finding = _finding()
        report = await analyze_repository(_quick(_build_ctx(None)))
        store, notifier = _CapturingStore(), _Notifier()
        ctx = _quick(_build_ctx(store), notifier=notifier)
        await _record_and_alert(ctx, report.model_copy(update={"findings": (finding,)}))
        assert len(notifier.titles) == 1
        assert store.stored[0].alert_keys == (alert_key(finding),)

    async def test_digest_keeps_only_the_tagged_repositories(self) -> None:
        now = datetime.now(UTC)
        rows: list[ReportSummary] = [
            _summary(overall=90.0, when=now, repo_signature=name, repo_name=name) for name in ("one", "two")
        ]
        digest = await compose_weekly_digest(
            history=_FakeStore(rows), repo_urls=frozenset({"https://example.com/two.git"})
        )
        assert [r.repo_name for r in digest.repos] == ["two"]

    def test_digest_line_has_no_markup_from_the_name(self) -> None:
        from spectra.use_cases.digest import Digest, render_digest_markdown

        delta = RepoDelta(
            repo_name="a\n# b",
            latest_score=1,
            previous_score=2,
            latest_grade="F",
            previous_grade="F",
            latest_findings=0,
        )
        body = render_digest_markdown(Digest(repos=(delta,), worst=(delta,), best=(), window_days=7))
        assert "\n# b" not in body


class TestTraces:
    @pytest.mark.parametrize(
        ("url", "label"),
        [
            ("/home/dana/work/api", "api"),
            ("https://user:pw@example.com/o/api?x=1", "https://example.com/o/api"),
            ("https://example.com/o/api", "https://example.com/o/api"),
        ],
    )
    def test_repo_label(self, url: str, label: str) -> None:
        assert public_repo_label(url, "api") == label

    def test_span_keeps_the_type_and_drops_the_message(self) -> None:
        tracer = InMemoryTracerAdapter()
        with pytest.raises(ValueError, match="private"), tracer.span("x"):
            raise ValueError("private text")
        (span,) = tracer.exporter.get_finished_spans()
        assert span.status.is_ok is False
        assert "private" not in span.to_json()
        assert "ValueError" in span.to_json()

    def test_cancelled_span_is_marked_as_failed(self) -> None:
        tracer = InMemoryTracerAdapter()
        with pytest.raises(asyncio.CancelledError), tracer.span("x"):
            raise asyncio.CancelledError
        (span,) = tracer.exporter.get_finished_spans()
        assert span.status.is_ok is False
        assert "CancelledError" in span.to_json()

    def test_failure_label(self) -> None:
        assert _failure_label(AgentError(ERRORS["SPEC-005"])) == "SPEC-005 AgentError"
        assert _failure_label(ValueError("private")) == "ValueError"


class TestRateLimit:
    async def test_planner_and_critique_take_a_token_too(self) -> None:
        class _Coordinator:
            taken = 0

            async def acquire(self, n_tokens: int = 1) -> None:
                self.taken += n_tokens

        coordinator = _Coordinator()
        critique = _build_ctx(None).specialists[0]
        critique.role = "critique"
        critique.run.return_value = AgentOutput(
            agent_role="critique",
            findings=(),
            tokens_used=1,
            duration_seconds=0.1,
            raw_response='{"validated_findings": [], "rejected_findings": []}',
        )
        ctx = dataclasses.replace(_build_ctx(None), critique_agent=critique, rate_coordinator=coordinator)
        await analyze_repository(ctx)
        assert coordinator.taken == 8


class TestModelAnswers:
    def test_allocations_keep_only_numbers(self) -> None:
        raw = '{"token_allocation": {"security": 10, "quality": "x", "performance": -1, "architecture": Infinity}}'
        assert _extract_token_allocations(raw) == {"security": 10}
        assert _extract_token_allocations('{"token_allocation": {"a": null}}') is None
        assert _extract_token_allocations("[1]") is None

    @pytest.mark.parametrize("value", [float("inf"), float("nan"), -3, "9" * 5000, "²", None])
    def test_bad_line_number_becomes_one(self, value: object) -> None:
        assert _coerce_line_start(value) == 1

    def test_merged_batches_add_up_their_cache_use(self) -> None:
        out = AgentOutput.model_validate(
            {
                "agent_role": "security",
                "findings": (),
                "tokens_used": 1,
                "duration_seconds": 1.0,
                "raw_response": "{}",
                "cache_usage": {"read_tokens": 5, "creation_tokens": 2},
            }
        )
        merged = merge_batches("security", [out, out])
        assert isinstance(merged, AgentOutput)
        assert (merged.cache_usage.read_tokens, merged.cache_usage.creation_tokens) == (10, 4)
