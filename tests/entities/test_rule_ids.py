"""Tests for the rule names that specialist findings carry."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from spectra.entities.models import INJECTION_RULE_ID
from spectra.entities.rule_ids import SPECIALIST_RULE_IDS, specialist_rule_id
from spectra.infrastructure.agents.specialist_prompts import SPECIALIST_CONFIGS

ALL_NAMES = [name for names in SPECIALIST_RULE_IDS.values() for name in names]


def test_names_are_unique_and_kebab_case() -> None:
    assert len(ALL_NAMES) == len(set(ALL_NAMES))
    assert all(re.fullmatch(r"[a-z]+(-[a-z]+)+", name) for name in ALL_NAMES)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("sql-injection", "sql-injection"), (" SQL-Injection ", "sql-injection"), ("made-up", ""), (None, ""), (7, "")],
)
def test_only_known_names_survive(value: object, expected: str) -> None:
    assert specialist_rule_id("security", value) == expected


def test_a_name_from_another_dimension_or_the_injection_marker_is_dropped() -> None:
    assert specialist_rule_id("quality", "sql-injection") == ""
    assert specialist_rule_id("security", INJECTION_RULE_ID) == ""


def test_every_prompt_lists_its_names_and_its_example_uses_one() -> None:
    for dimension, _, prompt, _ in SPECIALIST_CONFIGS.values():
        listed = re.search(r"<rule_ids>\n(.*?)\n</rule_ids>", prompt, re.DOTALL)
        assert listed is not None
        assert tuple(line[2:] for line in listed[1].splitlines()) == SPECIALIST_RULE_IDS[dimension]
        examples = re.findall(r'"rule_id": "([a-z-]+)"', prompt)
        assert examples
        assert set(examples) <= set(SPECIALIST_RULE_IDS[dimension])


def test_docs_list_every_name() -> None:
    text = (Path(__file__).resolve().parents[2] / "docs/rule-ids.md").read_text(encoding="utf-8")
    assert re.findall(r"^- `([a-z-]+)`$", text, re.MULTILINE) == ALL_NAMES
