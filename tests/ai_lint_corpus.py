"""Load and score the labelled ai-lint corpus in ``golden_files/ai_lint``.

Run ``python -m tests.ai_lint_corpus`` for the per-rule table published in
``docs/ai-lint.md``. Cases go through the real filesystem source, so the
walker, the YAML parser and the rules are all measured.
"""

from __future__ import annotations

import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import yaml

from spectra.infrastructure.ai_lint_source import FileAgentSource
from spectra.use_cases.ai_lint import lint_repository
from spectra.use_cases.ai_lint_rules import ALL_RULES

CORPUS_DIR = Path(__file__).resolve().parents[1] / "golden_files" / "ai_lint"


@dataclass(frozen=True)
class Case:
    """One labelled repository. ``expect`` is what a reviewer would report."""

    rule_file: str
    case_id: str
    expect: frozenset[str]
    known_gap: str
    files: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class RuleScore:
    """How one rule did over every case in the corpus."""

    rule_id: str
    correct: int
    false_alarms: int
    missed: int


def load_cases() -> list[Case]:
    """Return every case, in file order."""
    return [_case(path.stem, raw) for path in sorted(CORPUS_DIR.glob("*.yml")) for raw in _entries(path)]


def _entries(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _case(rule_file: str, raw: dict) -> Case:
    return Case(
        rule_file=rule_file,
        case_id=raw["id"],
        expect=frozenset(raw["expect"]),
        known_gap=raw.get("known_gap", ""),
        files=tuple(raw["files"].items()),
    )


def fired_rules(case: Case, root: Path) -> frozenset[str]:
    """Write the case under ``root``, scan it, and return the rule ids that fired."""
    for name, content in case.files:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return frozenset(f.rule_id for f in lint_repository(FileAgentSource(), str(root)).findings)


def score(cases: list[Case]) -> list[RuleScore]:
    """Count correct reports, false alarms and misses per rule."""
    correct: Counter[str] = Counter()
    false_alarms: Counter[str] = Counter()
    missed: Counter[str] = Counter()
    for case in cases:
        with tempfile.TemporaryDirectory() as tmp:
            fired = fired_rules(case, Path(tmp))
        correct.update(fired & case.expect)
        false_alarms.update(fired - case.expect)
        missed.update(case.expect - fired)
    ids = [rule.rule_id for rule in ALL_RULES]
    return [RuleScore(i, correct[i], false_alarms[i], missed[i]) for i in ids]


def render(scores: list[RuleScore], case_count: int) -> str:
    """Render the Markdown table for the docs."""
    rows = [f"| `{s.rule_id}` | {s.correct} | {s.false_alarms} | {s.missed} |" for s in scores]
    totals = [sum(getattr(s, field) for s in scores) for field in ("correct", "false_alarms", "missed")]
    total = f"| **All {case_count} cases** | {totals[0]} | {totals[1]} | {totals[2]} |"
    return "\n".join(["| Rule | Correct reports | False alarms | Missed |", "|---|---|---|---|", *rows, total])


if __name__ == "__main__":
    all_cases = load_cases()
    print(render(score(all_cases), len(all_cases)))
