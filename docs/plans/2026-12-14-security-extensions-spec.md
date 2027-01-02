# Spectra security extensions: intent and spec

**Date:** 2026-12-14 · **Status:** Revised after adversary review, for maintainer decision · **Baseline:** v0.9.2 (main @ 8e20bd0)

Spectra stays a repo grader, and its security grade should be backed by
deterministic checks. The first one, `spectra ai-lint`, covers a gap other free
tools leave open: AI agents in GitHub Actions that read attacker-controlled text
while holding secrets. It needs no API key and executes nothing. Model and
prompt upgrades to Opus 5.5 come after a cache-key fix and a minimal eval
harness, so the change can be measured.

## 1. Intent

- **Positioning:** "a repo grader whose security grade is backed by
  deterministic checks". Spectra is not becoming a second, general security
  scanner, and it should say "run it next to zizmor, OSV-Scanner and your SAST".
- **Users:** maintainers of small and mid-size OSS repos that run AI agents in CI
  (issue triage bots, PR reviewers, Claude/Codex/Gemini actions).
- **Programme fit, stated honestly:** Codex for OSS judges usage, ecosystem
  importance and active maintenance. Claude for OSS hard thresholds (200K
  downloads, 20+ outside contributors) are out of reach from 150 downloads a
  month. Features alone will not qualify Spectra. What can help: a keyless
  command people can try in one line, a labelled corpus other tools can use, the
  OpenAI provider (PR 96) so Codex can drive PR review, and a steady release
  cadence.
- **Principles:** deterministic before LLM; never execute repository code by
  default; fail closed on attacker-controlled input; degrade, never fail, when a
  network feed is down; downgrade a doubtful finding, never silently drop it;
  every accuracy claim backed by a pinned, reproducible run.

## 2. Landscape (checked 14 Dec 2026)

| Tool | Licence | What it covers | Gap for Spectra |
|---|---|---|---|
| [zizmor](https://docs.zizmor.sh/audits/) | MIT | 42 general workflow audits | No AI-specific audit |
| [sisakulint](https://sisaku-security.github.io/lint/docs/rules/aiactionpromptinjection) | — | Workflow linter with a few AI-action rules | Narrow AI rule set |
| [Trail of Bits agentic-actions-auditor](https://trailofbits.com/skills/agentic-actions-auditor/) | — | 9 AI-workflow checks, run by an LLM as a skill | Not a deterministic CLI |
| [AgentShield](https://github.com/affaan-m/agentshield) | MIT | 268 rules over `.claude/` config, SARIF, Action | Claude settings already well covered |
| [agentscanner](https://pypi.org/project/agentscanner/0.5.0/) | Apache-2.0 | Claude settings, hooks, MCP, skills | Same |
| [Snyk Agent Scan](https://github.com/snyk/agent-scan) | Apache-2.0 | MCP and skills; starts servers, calls Snyk API | Needs token and network |
| [GitHub AI code scanning](https://github.blog/changelog/2026-10-28-code-scanning-for-ai-applications-in-public-preview/) | GHAS | LLM-app code patterns | Paid licence |
| TAINTAWI ([arXiv 2605.07135](https://arxiv.org/pdf/2605.07135)) | research | Static taint over 13,392 agentic workflows, 95.6% precision | Research artefact, not a maintained tool |

Spectra's distinct contribution is narrow: deterministic AI-workflow rules that
fail closed, inside a grader that already signs its reports, plus a labelled
corpus with per-rule precision.

## 3. Plan and ranking (after review)

| Order | Item | Effort | Status |
|---|---|---|---|
| 1 | `spectra ai-lint` v1: AI-workflow rules, fail-closed scope, sanitised output, SARIF | S-M | **Implemented in this PR** |
| 2 | Cache-key fix: key on resolved per-role model and effort (live bug) | S | After PR 96 merges (same functions) |
| 3 | `ai-lint` distribution: keyless Action mode with SARIF upload, pre-commit hook, keyless CI job | S | **Implemented** (25 Dec 2026) |
| 4 | `ai-lint` corpus: labelled vulnerable and safe twins per rule, per-rule precision on pinned real repos | M | **First version implemented** (25 Dec 2026): labelled cases per rule, one survey of published packages. Too few real findings for per-rule precision |
| 5 | Minimal eval harness for `analyze` (needs seeded-bug repos built and labelled) | M-L | After 2 |
| 6 | Model and harness update to Opus 5.5 (checklist in §7) | M | After 5 |
| 7 | Merge `ai-lint` findings into `analyze` reports (merge contract in §4) | M | **Implemented** (29 Dec 2026): own `ai_lint` report section, unscored |
| 8 | SBOM fixes and dependency-vulnerability matching (§6) | M-L | **First version implemented** (29 Dec 2026): opt-in `--check-deps`, unscored |
| — | Not now: SARIF ingest, LLM-app lens, adversary pass, CVE reachability, test generation, specialist tools | — | Revisit after usage data |

## 4. Spec A: `spectra ai-lint` v1

**Command:** `spectra ai-lint [PATH] [--format text|json|sarif] [-o FILE] [--fail-on none|critical|high|medium|low]`.
Exit 0 clean or below threshold (default `none`), 1 gate, 2 usage or I/O.
Renamed from `agent-scan` to avoid Snyk's "Agent Scan".

**Scope:** `.github/workflows/*.y{a,}ml`, `action.y{a,}ml` at the root and under
`.github/actions/*/`, and agent instruction files (`AGENTS.md`, `CLAUDE.md`,
`CLAUDE.local.md`, `GEMINI.md`, `SKILL.md`, `.cursorrules`, `.windsurfrules`,
`.clinerules`, `.github/copilot-instructions.md`, `.github/instructions/`,
`.github/prompts/`, `.github/agents/`, `.cursor/rules/`, `.windsurf/rules/`,
`.amazonq/rules/`, `.claude/{commands,agents}/`). Known agent configs without
rules yet (`.claude/settings.json`, MCP configs, `.claude-plugin/`,
`.codex/config.toml`, `.vscode/tasks.json`, devcontainer …) are listed as
"present but not analysed".

**Fail-closed scope contract:**
1. Scope is decided by path only. `.gitignore` and `.spectraignore` are not applied.
2. `os.walk(followlinks=False)`. A symlinked file is read only if it resolves to a
   regular file inside the root; otherwise it is reported and not read. A
   symlinked directory under `.github`, `.claude`, `.cursor`, `.windsurf` or
   `.amazonq` is reported, not followed.
3. Only regular files up to 1 MB are read; FIFOs and devices are never opened.
4. YAML is composed with `SafeLoader` into a line-preserving tree, capped at
   20,000 nodes and depth 64 (alias bombs). Duplicate keys are refused because
   parsers disagree on which value wins.
5. Any refusal above becomes `ai-lint-unreadable` (high), counted by `--fail-on`.
6. All attacker text (paths, evidence) is sanitised once in the use case:
   control, bidi, zero-width and tag characters shown as `<U+XXXX>`, a leading
   `::` neutralised, length capped. The text renderer also escapes Rich markup.

**Rules:** see [docs/ai-lint.md](../ai-lint.md). Each rule has one fixed severity
and an id that matches the inline-pragma regex, so waivers work when findings
join `analyze`. Severity depends on preconditions by splitting rules (critical
PR-head checkout vs high privileged trigger vs low ungated comment trigger), not
by varying one rule's severity. zizmor duplicates (`persist-credentials`,
`write-all`) were dropped.

**AI-step recognition:** known actions, AI CLIs, model-provider secrets passed to
any step, local composite actions and local reusable workflows (resolved up to
depth 3). Remote reusable workflows that receive model keys get a low
"could not verify" finding.

**Layers:** entities `ai_lint.py`; use cases `ai_lint.py`, `ai_lint_rules.py`,
`ai_lint_yaml.py`, `ai_lint_text.py`, `ai_lint_paths.py`, port
`AgentFileSourcePort`; adapters `ai_lint_cli.py`, `ai_lint_presenter.py`;
infrastructure `ai_lint_source.py`, wired in `main.py`.

**Merge contract for item 7 (not in v1):** a Layer 2 `to_finding()` mapping; a
`deterministic` provenance that bypasses CritiqueAgent and stays out of the score
until item 4 measures noise; `Finding` identity including `rule_id`; one SARIF
builder in Layer 3 with `rules[]` and `helpUri`; suppression through
`.spectra-waivers.yml` only (JSON and YAML configs can't carry pragmas reliably).

**As built (29 Dec 2026):** the findings live in `AnalysisReport.ai_lint` instead of being
mapped into `Finding`. A separate field keeps them out of dedup, the CritiqueAgent, the
score, policy gates and history without a provenance check in each place. If they are ever
scored, `to_finding()` is the step to add.

**Acceptance (met in this PR):** a positive and negative test per rule; hostile
input tests for each bypass in the contract; exit codes; SARIF shape; no key or
network; Spectra's own repo scans clean. A manual run over 8 public repos found
13 pattern matches after fixing three false-positive sources the run exposed (a
GitHub PAT named after a provider, schedule-only triggers, non-AI reusable
workflows). That sample is too small for a precision claim; item 4 produces one.

## 5. Spec B (item 2): cache-key fix

`_composite_model_versions()` and `_composite_prompt_versions()` in `main.py` are
argument-less and `lru_cache`d, built from import-time defaults plus hardcoded
`claude-opus-4-7` literals; per-role overrides and effort never reach the cache
key. A `--model` or `--effort` run can return a report cached under different
settings. Fix: key on the resolved per-role `(model, effort)` map and pass it to
`bind_run_context`. PR 96 edits the same functions to add the provider, so this
lands after PR 96 merges.

## 6. Spec C (item 8): dependency vulnerabilities

The review found the SBOM path is not ready to feed a vulnerability gate:
- `sbom_detection.py` is not wired into `analyze` (glossary lists #58 as "Designed").
- Direct dependencies only (`pyproject.toml`, `package.json`, `go.mod`); no lockfiles, so most real CVE and malware hits (transitive) are missed.
- PyPI versions exist only for `==` pins; npm ranges are stripped to their floor.
- Scoped npm purls are encoded `pkg:npm/@scope%2Fname`; the purl spec wants `pkg:npm/%40scope/name`.

So the first step is fixing purls and adding lockfile parsing (`uv.lock`,
`requirements*.txt` with `==`, `package-lock.json`, `pnpm-lock.yaml`, `go.sum`).
Until then the honest guidance is "emit the SBOM and run OSV-Scanner on it".
When OSV matching is built: a `VulnerabilityFeedPort` returning `Result`;
queries by `{ecosystem, name, version}` for resolved versions only, never
versionless; `unresolved` is never reported as clean; an explicit egress flag
decoupled from `--classification`; a new SPEC-015 "advisory feed unreachable";
`on_feed_error: fail` whenever a blocking key (`block_on_kev`,
`block_on_malicious`) is set; skip private scopes; an audit event with hosts and
counts; an `advisory_cache` table keyed by day bucket so expiry stays key-based.

**As built (29 Dec 2026):** `spectra analyze --check-deps`, off by default, writes an
unscored `AnalysisReport.dependency_audit` section. Differences from the text above:
- Go versions come from `go.mod`, not `go.sum`. `go.sum` also lists versions the build
  does not select, which would give false matches.
- Not built: `advisory_cache` (every run asks again), `block_on_kev`, `block_on_malicious`
  and `on_feed_error`. Nothing gates on these findings yet.
- `sbom_detection.py` and the CycloneDX emitter are still not wired in. The check has its
  own lockfile parsers, because the SBOM detectors read declared ranges, not locked versions.

## 7. Model and harness update checklist (item 6)

| Change | Why | Blocks or tune |
|---|---|---|
| New ADR superseding ADR-003/008 | Opus 5.5 always thinks; "adaptive thinking for CritiqueAgent only" cannot hold | Blocks |
| Always send `effort` | Opus 5.5 defaults to `medium`; `effort=None` paths silently drop a level | Blocks |
| Model id in 6+ places (`ModelId`, two `_OPUS_TIER_MODELS`, defaults, prompts module, `main.py`, agent constructors; 63 test references) | "One constant" is not true today | Blocks |
| Effort validator rejects `xhigh`/`max` outside Opus 4.x | Would block Opus 5.5, Sonnet 5.5, Haiku 5.5 | Blocks |
| Pricing table ($5/$25, cache read 0.10x) | Opus 5.5 is $4/$20, cache read 0.05x; SPEC-014 caps drift | Blocks |
| Structured outputs need a wire DTO without `ge`/`le` constraints | `Finding.confidence` bounds aren't allowed in the schema; keep Pydantic validation before merge | Tune |
| SDK pin `anthropic>=0.40,<1.0` | `output_config.format` needs a newer floor; check the `httpx` import | Blocks structured outputs |
| Refusals: `stop_reason: refusal` gets SPEC-016, decide if it counts toward SPEC-007; batch path can't use `fallbacks` | Today a refusal is retried as SPEC-005 | Tune |
| Specialists `xhigh` to `high`, measure SPEC-006 timeout rate at 120 s | Anthropic: reserve `xhigh` for measured gains | Tune |
| Prompt cleanup: drop the chain-of-thought scaffold, Spectra filenames in the MetaPrompter, the 5-15 findings quota; tell the model the 0.7 confidence cut | Opus 5.5 prompting guide | Tune |
| Try Haiku 5.5 or Sonnet 5.5 for the MetaPrompter and docs agent | Cost | Tune |

## 8. Decisions for the maintainer

1. Keep `ai-lint` findings out of the Security score until the corpus measures
   noise (recommended), or count them from the merge.
2. Approve upstreaming the AI-workflow audits to zizmor later (an external PR,
   needs your explicit go).
3. Which key and monthly cap fund the eval runs.

## 9. Adversary review record

Three fresh-context Fable 5.2 reviewers (AppSec, OSS adoption, architecture)
attacked the first draft. Changes made:

| Finding | Severity | Change |
|---|---|---|
| "No MIT tool offers this" was false (AgentShield, agentscanner, codegate, sisakulint) | Blocker | Claim removed; landscape table; scope narrowed to AI workflows |
| Ignore files, size cap and parse errors let an attacker get a clean pass | Blocker | Fail-closed scope contract (§4) |
| Workflow rules missed env indirection, PR-head checkout, composite actions, reusable workflows, `workflow_run` | Blocker | All added |
| Eval harness would measure the cache, not the model | Blocker | Cache-key fix moved to its own prerequisite (§5) |
| Spec B premise wrong: SBOM unwired, direct deps only, wrong versions, bad purls | Blocker | Spec B rewritten with prerequisites (§6) |
| Severities inconsistent, patched-CVE rules fire on features | Major | Claude-settings rules deferred; severities fixed per rule; zizmor duplicates dropped |
| Scanner attackable: symlinks, alias bombs, output injection | Major | Walker, YAML budget and sanitiser, each with a test |
| Merge into `analyze` breaks dedup, SARIF, waivers | Major | Merge contract written; rule ids match the pragma regex |
| Distribution missing (Action needs a key, no pre-commit) | Major | Item 3 |
| Scope too big for a weekly cadence; contributor-track rationale reads as padding | Major/Minor | Six items moved to "not now"; rationale dropped |
| §6 migration list incomplete | Major | §7 checklist |
| Command name collides with Snyk Agent Scan | Major | Renamed `ai-lint` |
