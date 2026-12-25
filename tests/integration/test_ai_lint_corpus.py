"""Every labelled ai-lint case must keep its recorded result."""

from __future__ import annotations

from pathlib import Path

import pytest

from spectra.use_cases.ai_lint_rules import ALL_RULES
from tests.ai_lint_corpus import Case, fired_rules, load_cases, render, score

CASES = load_cases()
DOCS = Path(__file__).resolve().parents[2] / "docs" / "ai-lint.md"


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.rule_file}/{c.case_id}")
def test_case_matches_its_label(case: Case, tmp_path: Path) -> None:
    fired = fired_rules(case, tmp_path)
    if case.known_gap:
        assert fired != case.expect, "gap closed: delete known_gap from this case"
    else:
        assert fired == case.expect


def test_case_ids_are_unique() -> None:
    ids = [c.case_id for c in CASES]
    assert len(ids) == len(set(ids))


def test_every_rule_has_a_risky_case_and_a_safe_twin() -> None:
    for rule in ALL_RULES:
        own = [c for c in CASES if c.rule_file == rule.rule_id]
        assert any(rule.rule_id in c.expect for c in own), rule.rule_id
        assert any(not c.expect for c in own), rule.rule_id


def test_published_table_is_current() -> None:
    assert render(score(CASES), len(CASES)) in DOCS.read_text(encoding="utf-8")
