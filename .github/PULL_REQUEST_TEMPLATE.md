## What changes, and why

<!-- One or two sentences. Link the issue: "Fixes #123". -->

## How you checked it

<!-- The commands you ran and what they showed. If something is untested, say so. -->

## Checklist

- [ ] `pytest tests/` passes, with a test for new behaviour
- [ ] `ruff check src/ tests/ evals/`, `ruff format --check src/ tests/ evals/` and `mypy src/` pass
- [ ] Scoring, critique or finding-parsing changes: `python -m evals check` passes
- [ ] User-visible changes: added a line under "Unreleased" in `CHANGELOG.md`
