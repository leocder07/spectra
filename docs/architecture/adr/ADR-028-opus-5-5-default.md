# ADR-028: Opus 5.5 as the default model; every agent thinks

## Status

Proposed (2026-12-26)
Supersedes [ADR-005](ADR-005-opus-4-7-migration.md) (Opus 4.7, per-role effort)
and [ADR-008](ADR-008-adaptive-thinking-supersedes-extended.md) (thinking for
the CritiqueAgent only)

## Context

All 8 agents run on `claude-opus-4-7`. Anthropic keeps it available until at
least 16 April 2027. Two newer Opus models cost 20% less per token:

| | Opus 4.7 | Opus 5.5 | Opus 5.6 |
|---|---|---|---|
| Input / output per million tokens | $5 / $25 | $4 / $20 | $4 / $20 |
| Cache read per million tokens | $0.50 | $0.20 | $0.20 |
| Thinking | Off unless asked for | Always on | Always on |
| Default effort | `high` | `medium` | `medium` |
| Zero data retention (ZDR) | Works | Works | Rejected unless Anthropic approves the organization |

Two facts force a decision rather than a one-line change:

1. **Thinking can't be turned off.** ADR-008 gave thinking to the
   CritiqueAgent alone. On either new model that rule can't be kept.
2. **Thinking uses up existing limits.** It counts toward `max_tokens` and
   the 120-second agent timeout, and effort is the only way to reduce it.

## Decision

**Default to `claude-opus-5-5`. Offer `claude-opus-5-6` as an opt-in.**

Opus 5.6 is the newer model at the same price, but it needs 30-day data
retention. Spectra sends source code with the user's own API key, and our
[DPA](../../legal/DPA.md) says ZDR organizations are covered. A 5.6 default
would make every agent fail for them. Users without that constraint can pass
`--model claude-opus-5-6`.

| Agent | Effort on Opus 4.7 | Effort now | `max_tokens` |
|---|---|---|---|
| MetaPrompter | `medium` | `low` | 5,000 to 16,000 |
| 6 specialists | `xhigh` | `medium` | 80,000 (same) |
| CritiqueAgent | `high` | `medium` | 64,000 (same), `task_budget` 80,000 (same) |

- **`medium` is Anthropic's recommended start** for Opus 5.5, and levels don't
  mean the same amount of work across models. `xhigh` also produces long
  turns, which the 120-second timeout would cut off.
- **The planner gets `low`**, the recommended level for a call that used to
  run without thinking. Its plan must still fit in 5K tokens; the larger cap
  is room for thinking.
- **CLAUDE.md agent rule 2 changes** to "`task_budget` and thinking summaries:
  CritiqueAgent only".
- **An older model keeps its old effort.** Picking Opus 4.7 without an effort
  gives `xhigh`, `high` and `medium` as before. Specialists on a model without
  `xhigh` (Opus 4.6, Sonnet, Haiku) get `high`.
- **Costs use the price of the model that ran.** `AgentOutput.model` records
  it. Otherwise `--max-cost-usd` would undercount a run pinned to Opus 4.7.
- **Prompts are unchanged**, so a later comparison isolates the model.

## Consequences

### Positive

- 20% lower list price, and 60% lower for cache reads.
- ZDR organizations keep working.
- One effort table per model family, so an upgrade no longer changes what a
  pinned model does.

### Negative

- **Grading quality and scan cost are unmeasured.** No live API calls were
  made for this change. The only eval set is hand-written and replays stored
  answers, so it can't show how a model grades. Findings, grades, run time
  and tokens per scan can all move.
- **Specialist thinking has a poor record here.** ADR-008 saw no measurable
  gain from it, and a project note says it made findings worse in a
  v0.2.0-era test. That was an older model and no data from it is in the
  repository, but it is the first thing a comparison should check.
- **More tokens may be billed.** Specialists and the planner now pay for
  thinking they didn't do before. Lower effort offsets this by an unknown
  amount.
- **Safety classifiers can decline a request.** Opus 5.5 can stop with
  `refusal`. Spectra logs the category and that agent fails with SPEC-005.
  It doesn't retry on another model.
- **Every cached result misses once** after the upgrade, because the model is
  part of the key.

## Alternatives considered

| Alternative | Verdict |
|---|---|
| Default to Opus 5.6 | Rejected for now: it breaks ZDR organizations. Revisit if Spectra can detect ZDR or Anthropic drops the requirement. |
| Keep the Opus 4.7 effort levels | Rejected. Opus 5.5 thinks more per turn at `xhigh`, and agents have 120 seconds. |
| Stay on Opus 4.7 | Works until at least April 2027, at a higher price. |
| Automatic fallback model on refusal | Deferred. It is a beta feature and can't be verified without live calls. |

## Before release

Compare both models on real repositories: findings, grades, tokens, cost and
timeouts. This needs paid API runs.

## References

- `src/spectra/entities/models.py`: `DEFAULT_MODEL`, `_DEFAULT_AGENT_CONFIGS`, `_MODEL_PRICES`
- `src/spectra/use_cases/resolve_agent_configs.py`: `_inherited_effort`
- `src/spectra/infrastructure/anthropic_adapter.py`: `_warn_if_incomplete`
- [Pricing](https://platform.claude.com/docs/en/about-claude/pricing),
  [What's new in Claude Opus 5.6](https://platform.claude.com/docs/en/models/opus-5-6/whats-new-opus-5-6),
  [Model deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations)
