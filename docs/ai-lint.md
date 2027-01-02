# `spectra ai-lint`: AI agents in CI

`spectra ai-lint` checks a repository's GitHub Actions workflows, local composite
actions and agent instruction files (`AGENTS.md`, `CLAUDE.md`, `.cursor/rules/` …)
for places where untrusted text can reach an AI agent that holds secrets.

- **No API key, no network.** It reads files and nothing else. It never starts an
  MCP server, runs a hook or executes a workflow.
- **Fails closed.** An in-scope file it cannot analyse (symlink out of the repo,
  over 1 MB, not UTF-8, invalid or duplicate-key YAML, a FIFO) is a high finding,
  not a silent pass.
- **Ignore files don't apply.** `.gitignore` and `.spectraignore` cannot hide a
  workflow or `AGENTS.md`: a PR could otherwise add an ignore line and silence the
  check in the same diff.

```bash
spectra ai-lint .                                          # text summary
spectra ai-lint . --format sarif -o ai-lint.sarif          # GitHub code scanning
spectra ai-lint . --fail-on high                           # gate: exit 1 on high or critical
```

Exit codes: `0` clean or below `--fail-on` (default `none`), `1` gate failed,
`2` usage or I/O error.

## Run it in CI without an API key

The GitHub Action has a keyless mode. It needs no secret, so it also works on pull
requests from forks.

```yaml
name: ai-lint
on: pull_request
permissions:
  contents: read
jobs:
  ai-lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: leocder07/spectra@v1
        with:
          mode: ai-lint
          fail-on: high        # default: critical
```

Findings are printed in the job log. For the Security tab, set `format: sarif` and grant
`security-events: write`; see [github-action.md](github-action.md#check-ai-agents-in-ci-without-an-api-key).

## Run it before each commit

With [pre-commit](https://pre-commit.com/):

```yaml
repos:
  - repo: https://github.com/leocder07/spectra
    rev: v0.9.7
    hooks:
      - id: spectra-ai-lint
```

The hook scans the whole repository on every commit, which takes about a second, and fails
on high or critical findings. To change that, set `args: [--fail-on, critical]`. It needs
Python 3.12 or newer.

Run it next to [zizmor](https://docs.zizmor.sh/), which covers general workflow
hardening (template injection, `persist-credentials`, excessive permissions). The
rules here are specific to AI agents and do not duplicate zizmor's.

## In `spectra analyze` reports

`spectra analyze` runs the same checks and lists the result in its own section,
labelled "not scored". The findings do not change any grade or finding count, and
`--fail-on` for `analyze` ignores them. To gate on them, run `spectra ai-lint`, or name
the rules under `forbidden_rule_ids` in `.spectra-policy.yml`. A named rule also fails
the run when the ai-lint scan could not finish or could not read one of the files.

| Output | Where |
|---|---|
| Terminal | One line under the scorecard with the count per severity |
| HTML | "AI Workflow Checks (not scored)" section |
| JSON | Top-level `ai_lint` object, separate from `findings` |
| SARIF | Results with an `ai-lint (not scored)` message prefix and `properties.scored: false` |
| PR comment | "AI workflow checks" list, only when there is a finding |

- The scan runs fresh every time, also when the rest of the report comes from cache.
- `--classification public` leaves the section out of the HTML, JSON and SARIF files.
- If the scan itself fails, `analyze` logs a warning and `ai_lint` is `null`. That means
  "did not run", not "clean".
- In SARIF, high and critical findings have level `error`, so they appear as code
  scanning alerts. If you also upload `spectra ai-lint` SARIF, you get each alert twice.

To suppress a finding, sign a waiver with its path, rule and severity:

```bash
spectra waive --file .github/workflows/triage.yml --rule-id ai-workflow-privileged-trigger \
  --severity high --reason "read-only triage bot" --waived-by alice
```

The report shows how many findings were waived. Inline `# spectra: ignore-next-line`
comments are ignored here, because the pull request being checked could add one.
Waivers apply to `analyze` only, not to the `spectra ai-lint` command.

## Rules

| Rule | Severity | Fires when |
|---|---|---|
| `ai-workflow-pr-head-checkout` | critical | An AI job on `pull_request_target` or `workflow_run` checks out the PR head (`pull_request.head.*`, `head_ref`, `refs/pull/`, `gh pr checkout`) with no `environment:` approval gate |
| `ai-workflow-privileged-trigger` | high | An AI job runs on `pull_request_target` or `workflow_run` |
| `ai-workflow-event-text-in-prompt` | high | An AI step's inputs, env or CLI command, or the job or workflow env of an AI job, interpolate issue, PR, comment or commit text (`title`, `body`, `message`, `head_ref`, `head_branch`, `label`, `toJSON(github.event)`). Text that is only tested, as in `contains(github.event.comment.body, '@bot')`, is not reported |
| `ai-workflow-wildcard-users` | high | `allowed_non_write_users`, `allow-users` or `allowed_bots` is `"*"`, unless the workflow only runs on `schedule` or `workflow_dispatch` |
| `ai-workflow-ai-output-to-shell` | high | A `run:` script interpolates `steps.<id>.outputs` of an AI step |
| `agent-files-hidden-unicode` | high | Zero-width, bidi-override, invisible-operator, tag or variation-selector-supplement characters in an agent file or workflow (ZWJ, ZWNJ, LRM, RLM, a leading BOM and subdivision-flag emoji are allowed) |
| `ai-lint-unreadable` | high | An in-scope file could not be analysed (see "Fails closed") |
| `ai-workflow-ungated-comment-trigger` | low | An AI job runs on issue, comment, review or discussion events and neither the job nor the AI step has an `if:` on `author_association` or the actor. It must compare with a fixed name or a trusted role: excluding one actor (`github.actor != 'x[bot]'`) or comparing two event fields does not count. `anthropics/claude-code-action` and `openai/codex-action` do, because they refuse users without write access, unless an `allow*` input relaxes that |
| `ai-workflow-unverified-reusable` | low | A remote reusable workflow receives a model API key, or `secrets: inherit` and its name suggests AI |

A step is an **AI step** when it uses a known AI action (`anthropics/claude-code-action`,
`openai/codex-action`, `google-github-actions/run-gemini-cli`, `actions/ai-inference`,
`leocder07/spectra`, PR-Agent, CodeRabbit), runs an AI CLI (`claude -p`, `codex exec`,
`gemini -p`, `aider -m`, `opencode run`, `gh copilot`, or calls the Anthropic or OpenAI
API), passes a model-provider secret such as `secrets.ANTHROPIC_API_KEY`, or uses a
local composite action (`uses: ./…`, in any folder) that does any of these. A model key in the
job or workflow `env` makes every job with a `run:` step under it an AI job. Local reusable workflows
are resolved too.

## What it does not cover yet

The report lists known agent-config files that are present but not analysed, so a clean
result is never read as "all agent config is safe": `.claude/settings.json`, `.mcp.json`
and other MCP configs, `.claude-plugin/`, `.codex/config.toml`, `.vscode/tasks.json`,
`.devcontainer/devcontainer.json` and similar. Rules for these are planned; see
`docs/plans/2026-12-14-security-extensions-spec.md`.

## How accurate it is

**Labelled corpus.** [`golden_files/ai_lint/`](../golden_files/ai_lint/README.md) holds
small risky setups and safe twins for each rule, written for this purpose. The table counts
every case, including the ones the tool gets wrong today, each with its reason.

| Rule | Correct reports | False alarms | Missed |
|---|---|---|---|
| `ai-workflow-pr-head-checkout` | 3 | 0 | 0 |
| `ai-workflow-privileged-trigger` | 2 | 2 | 1 |
| `ai-workflow-event-text-in-prompt` | 3 | 0 | 1 |
| `ai-workflow-wildcard-users` | 2 | 1 | 0 |
| `ai-workflow-ai-output-to-shell` | 1 | 1 | 1 |
| `ai-workflow-ungated-comment-trigger` | 4 | 1 | 0 |
| `ai-workflow-unverified-reusable` | 2 | 0 | 0 |
| `agent-files-hidden-unicode` | 2 | 0 | 0 |
| `ai-lint-unreadable` | 2 | 0 | 0 |
| **All 49 cases** | 21 | 5 | 3 |

These cases were chosen to probe the rules, so the counts are not a real-world error rate.
The false alarms and misses are known limits:

- A `pull_request_target` job that only runs for maintainers is still reported.
- A test suite that receives a model key counts as an AI agent.
- An access check done in an earlier job is not seen.
- A local composite action is checked on its own, not in the context of its callers.
- An AI action's fixed outputs (`conclusion`) are treated like model text.
- Data is not followed through step outputs, files or other jobs.
- An agent with no known action, command or model key is not recognised.

**Published packages.** On 25 December 2026 we scanned the workflow and agent files inside
547 PyPI source packages (1,499 workflows, 28 of them with an AI step, and 2,222 agent
instruction files). The packages were picked by hand or for AI-related names and
dependencies, so they are not a random sample. We read every finding:

| | Findings | Correct | False alarms |
|---|---|---|---|
| v0.9.2 | 12 | 7 | 5 |
| v0.9.3, with the fixes those 5 led to | 7 | 7 | 0 |

The second row is measured on the same packages the fixes came from, so expect some false
alarms elsewhere. Twelve findings are too few for a per-rule rate. No finding came from
hidden characters in the 2,222 instruction files. We don't name packages with findings.

Findings are pattern matches, not proof of exploitability. A rule can fire on a setup
that is safe by design (for example a triage bot with read-only tools). In `analyze`
reports, suppress those with a [signed waiver](#in-spectra-analyze-reports).

## References

- [PromptPwnd (Aikido, Dec 2025)](https://aikido.dev/blog/promptpwnd-github-actions-ai-agents)
- [GitInject (arXiv 2606.09935)](https://arxiv.org/abs/2606.09935)
- [Rules-file backdoor (Pillar Security)](https://pillar.security/blog/new-vulnerability-in-github-copilot-and-cursor-how-hackers-can-weaponize-code-agents)
- [GitHub Actions security hardening](https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions)
- [Trail of Bits agentic-actions-auditor](https://trailofbits.com/skills/agentic-actions-auditor/)
