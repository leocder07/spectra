# LLM providers

Spectra runs its 8 agents on one LLM provider per run. Anthropic is the
default. OpenAI is the second provider.

| | Anthropic (default) | OpenAI |
|---|---|---|
| Select with | nothing, or `--provider anthropic` | `--provider openai` or `SPECTRA_PROVIDER=openai` |
| API key | `ANTHROPIC_API_KEY` | `OPENAI_API_KEY` |
| Default model, all 8 agents | `claude-opus-4-7` | `gpt-6.3-astra` |
| Other models | `claude-opus-4-6`, `claude-sonnet-4-6`, `claude-haiku-4-5` | none yet |
| API | Messages API, streaming | Responses API |
| Effort (`--effort`, `--<role>-effort`) | `output_config.effort` | `reasoning.effort` |
| CritiqueAgent | adaptive thinking + `task_budget` | reasoning at the critique effort (no task budget) |
| Prompt caching | explicit `cache_control` on the stable prefix | automatic; Spectra sends a `prompt_cache_key` derived from the stable prefix |
| Stored by the provider | per Anthropic's API policy | `store: false` on every request |

OpenAI is listed as a sub-processor (used only when selected) in
[`docs/legal/SUBPROCESSORS.md`](legal/SUBPROCESSORS.md), with its retention terms.

## Quick start with OpenAI

```bash
pip install --upgrade spectra-ai
export OPENAI_API_KEY=sk-...
spectra analyze https://github.com/owner/repo --provider openai
```

Every flag works the same way on both providers. The per-agent effort
defaults are the same: MetaPrompter `medium`, the 6 specialists `xhigh`,
CritiqueAgent `high`. GPT-6.3 Astra accepts every Spectra effort level
(`low`, `medium`, `high`, `xhigh`, `max`).

```bash
# Cheaper OpenAI run: high effort for the specialists, skip the critic
spectra analyze . --provider openai --effort high --quick
```

## Rules

- **One provider per run.** All 8 agents use the selected provider. A
  model from the other provider is rejected before the run starts:

  ```
  ✗ Invalid agent config: Model(s) not served by provider 'openai': [...]
  ```

- **Separate caches.** The provider is part of the cache key, so a report
  cached from a Claude run never answers an OpenAI run, and the reverse.
  Anthropic cache keys are unchanged from earlier releases.
- **Same pipeline.** The OpenAI adapter sits behind the same
  `LoggingDecorator → RetryDecorator` chain. Rate limits map to SPEC-003
  and connection or 5xx errors to SPEC-002, with the same retry policy
  (see [error codes](error-codes.md)). The SDK's own retries are off so
  backoff is not doubled.

## Known gaps

- **Longer agent time limit.** Each specialist gets 600 seconds on OpenAI,
  against 120 seconds on Anthropic. In the first live run (30 Dec 2026),
  all six OpenAI specialists at `xhigh` effort hit the 120-second limit.
  A full OpenAI scan can therefore take well over Spectra's usual
  5 minutes.

- **Cost estimates use Claude Opus pricing.** `--max-cost-usd`, the
  report's cost line, and per-agent cost spans price tokens at Opus 4.7
  rates on both providers. Treat the number as a rough estimate on the
  OpenAI path.
- **Batch API is Anthropic-only.** `AnthropicBatchAdapter` has no OpenAI
  sibling yet.
- **GitHub Action.** `action.yml` takes an `anthropic-api-key` input
  only. An `openai-api-key` / `provider` input is follow-up work.
- **Reasoning headroom.** OpenAI counts hidden reasoning tokens against
  `max_output_tokens`. The adapter adds 16,000 tokens of headroom on top
  of each agent's output cap. A response cut short logs a warning.

## Adding a model

1. Add the id to `OpenAIModelId` (or `AnthropicModelId`) in
   `src/spectra/entities/models.py`.
2. If it accepts `xhigh` or `max`, add it to that level's set in
   `_RESTRICTED_EFFORTS` there.
3. Add it to `_ALLOWED_MODELS` in `src/spectra/adapters/cli_controller.py`.

Design background: [ADR-026](architecture/adr/ADR-026-multi-cloud-llm-gateway.md)
(sibling adapters behind the existing `LLMGateway` port).
