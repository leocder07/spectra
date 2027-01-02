"""End-to-end behaviour of the eval harness on the committed data."""

from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from evals import __main__ as cli
from evals.gateways import prompt_sha256
from evals.models import ROLES, VARIANTS, EvalError
from evals.report import SYNTHETIC_NOTICE, render, render_comparison
from evals.runner import capture_responses, evaluate
from evals.store import DATA_ROOT, Store


class _FakeModel:
    """Answers like a model would: one fixed JSON body per call type."""

    def __init__(self) -> None:
        self.calls = 0

    async def analyze(self, *args, **kwargs) -> str:
        self.calls += 1
        return json.dumps({"findings": [], "repo_language": "python", "focus_areas": [], "token_allocation": {}})

    async def analyze_with_thinking(self, *args, **kwargs) -> str:
        self.calls += 1
        return json.dumps({"validated_findings": [], "rejected_findings": []})


@pytest.fixture
def store(tmp_path) -> Store:
    """A writable copy of the committed eval data."""
    shutil.copytree(DATA_ROOT, tmp_path / "evals")
    return Store(tmp_path / "evals")


def _run(coro):
    """Run ``coro`` on its own loop, leaving no loop behind for later tests."""
    return asyncio.run(coro, loop_factory=asyncio.new_event_loop)


async def _record_set(store: Store, name: str) -> None:
    for case in store.cases():
        for variant in VARIANTS:
            responses = await capture_responses(store.files(case, variant), _FakeModel())
            store.write_responses(store.responses_path(name, case, variant), responses)
    meta = {"kind": "recorded", "description": "test"}
    (store.root / "recordings" / name / "set.json").write_text(json.dumps(meta))


def _edit_response(store: Store, target: str, role: str, response: object) -> None:
    path = store.root / "recordings" / "synthetic" / f"{target}.json"
    data = json.loads(path.read_text())
    data[role]["response"] = response
    path.write_text(json.dumps(data))


# ── Committed data ────────────────────────────────────────────


def test_synthetic_set_matches_its_baseline():
    assert cli.main(["check", "synthetic"]) == 0, "run 'python -m evals run', then 'check --update' if intended"


def test_synthetic_set_covers_every_outcome():
    cases = {c.case_id: c for c in evaluate(Store(), "synthetic").cases}
    assert cases["layer-violation"].severity == "medium"  # critique lowered it from critical
    assert cases["stale-docs"].status == "missed"  # below the confidence cut
    assert cases["swallowed-error"].status == "lost"  # critique rejected it
    assert not cases["sql-injection"].false_alarm  # critique removed the false alarm
    assert cases["unpinned-install"].false_alarm
    assert not cases["unpinned-install"].severity_ok


def test_fix_only_touches_the_labelled_file():
    store = Store()
    for case in store.cases():
        flawed, fixed = store.files(case, "flawed"), store.files(case, "fixed")
        assert flawed.keys() == fixed.keys()
        assert [p for p in flawed if flawed[p] != fixed[p]] == [case.label.file]
        assert case.label.line_end <= len(flawed[case.label.file].splitlines())


# ── Provenance ────────────────────────────────────────────────


def test_prompt_hash_ignores_only_the_fence_token():
    assert prompt_sha256("s", "<<<SPECTRA-DATA-aB_1->>> x") == prompt_sha256("s", "<<<SPECTRA-DATA-zz>>> x")
    assert prompt_sha256("s", "x") != prompt_sha256("s", "y")
    assert prompt_sha256("s", "x") != prompt_sha256("t", "x")


def test_capture_stores_model_effort_and_hash():
    store, model = Store(), _FakeModel()
    responses = _run(capture_responses(store.files(store.cases()[0], "flawed"), model))
    assert model.calls == len(ROLES)
    assert all(r.model and r.effort and r.prompt_sha256 for r in responses.values())


def test_recorded_set_replays_and_then_goes_stale(store):
    _run(_record_set(store, "fake"))
    result = evaluate(store, "fake")
    assert result.kind == "recorded"
    assert result.models == ("claude-opus-5-5",)
    assert SYNTHETIC_NOTICE not in render(result)

    source = store.root / "cases" / "sql-injection" / "flawed" / "app" / "routes.py"
    source.write_text(source.read_text() + "\n# edited\n")
    with pytest.raises(EvalError, match=r"sql-injection/flawed: .*prompt changed"):
        evaluate(store, "fake")


def test_synthetic_and_recorded_sets_are_not_compared():
    synthetic = evaluate(Store(), "synthetic")
    with pytest.raises(EvalError, match="cannot compare"):
        render_comparison(synthetic, synthetic.model_copy(update={"kind": "recorded"}))


# ── Failure handling ──────────────────────────────────────────


@pytest.mark.parametrize("role", ["security", "critique"])
def test_unparseable_response_counts_as_an_agent_failure(store, role):
    _edit_response(store, "sql-injection/flawed", role, "no JSON here")
    result = evaluate(store, "synthetic")
    assert result.summary.failed_agents == 1
    assert next(c for c in result.cases if c.case_id == "sql-injection").flawed.failed_agents == (role,)


def test_skipped_critique_is_not_a_failure(store):
    for role in ("security", "quality"):
        _edit_response(store, "sql-injection/flawed", role, "no JSON here")
    case = next(c for c in evaluate(store, "synthetic").cases if c.case_id == "sql-injection")
    assert case.flawed.failed_agents == ("security", "quality")


def test_unusable_plan_names_the_case(store):
    _edit_response(store, "sql-injection/flawed", "meta_prompter", "no JSON here")
    with pytest.raises(EvalError, match="sql-injection/flawed"):
        evaluate(store, "synthetic")


def test_missing_response_is_an_error(store):
    path = store.root / "recordings" / "synthetic" / "sql-injection" / "fixed.json"
    path.write_text(json.dumps({"security": {"response": {}}}))
    with pytest.raises(EvalError, match="no response for meta_prompter"):
        evaluate(store, "synthetic")


# ── Command line ──────────────────────────────────────────────


def test_run_labels_synthetic_results(capsys):
    assert cli.main(["run"]) == 0
    assert SYNTHETIC_NOTICE in capsys.readouterr().out


def test_unknown_set_exits_2(capsys):
    assert cli.main(["run", "nope"]) == 2
    assert "missing file" in capsys.readouterr().err


def test_check_reports_a_changed_result_until_updated(store, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Store", lambda: store)
    _edit_response(store, "sql-injection/flawed", "security", {"findings": []})
    assert cli.main(["check"]) == 1
    assert "differs from its baseline" in capsys.readouterr().out
    assert cli.main(["check", "--update"]) == 0
    assert cli.main(["check"]) == 0


def test_compare_lists_changed_cases(store, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Store", lambda: store)
    shutil.copytree(store.root / "recordings" / "synthetic", store.root / "recordings" / "other")
    _edit_response(store, "sql-injection/flawed", "security", {"findings": []})
    assert cli.main(["compare", "synthetic", "other"]) == 0
    out = capsys.readouterr().out
    assert "sql-injection\n  status: missed -> found\n" in out
    assert "stale-docs" not in out


def test_compare_shows_changes_the_table_has_no_column_for(store):
    before = evaluate(store, "synthetic")
    _edit_response(store, "stale-docs/fixed", "critique", "no JSON here")
    after = evaluate(store, "synthetic")
    assert "stale-docs\n  fixed.failed_agents: none -> critique" in render_comparison(before, after)


def test_output_fits_80_columns(store, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Store", lambda: store)
    _edit_response(store, "sql-injection/flawed", "security", {"findings": []})
    for argv in (["run"], ["check"], ["compare", "synthetic", "synthetic"]):
        cli.main(argv)
    assert max(len(line) for line in capsys.readouterr().out.splitlines()) <= 80
