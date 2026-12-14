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

Run it next to [zizmor](https://docs.zizmor.sh/), which covers general workflow
hardening (template injection, `persist-credentials`, excessive permissions). The
rules here are specific to AI agents and do not duplicate zizmor's.

## Rules

| Rule | Severity | Fires when |
|---|---|---|
| `ai-workflow-pr-head-checkout` | critical | An AI job on `pull_request_target` or `workflow_run` checks out the PR head (`pull_request.head.*`, `head_ref`, `refs/pull/`, `gh pr checkout`) with no `environment:` approval gate |
| `ai-workflow-privileged-trigger` | high | An AI job runs on `pull_request_target` or `workflow_run` |
| `ai-workflow-event-text-in-prompt` | high | An AI step's inputs, env or CLI command, or the job or workflow env of an AI job, interpolate issue, PR, comment or commit text (`title`, `body`, `message`, `head_ref`, `head_branch`, `label`, `toJSON(github.event)`) |
| `ai-workflow-wildcard-users` | high | `allowed_non_write_users`, `allow-users` or `allowed_bots` is `"*"` |
| `ai-workflow-ai-output-to-shell` | high | A `run:` script interpolates `steps.<id>.outputs` of an AI step |
| `agent-files-hidden-unicode` | high | Zero-width, bidi-override, invisible-operator, tag or variation-selector-supplement characters in an agent file or workflow (ZWJ, ZWNJ, LRM, RLM, a leading BOM and subdivision-flag emoji are allowed) |
| `ai-lint-unreadable` | high | An in-scope file could not be analysed (see "Fails closed") |
| `ai-workflow-ungated-comment-trigger` | low | An AI job runs on issue, comment, review or discussion events and neither the job nor the AI step has an `if:` on `author_association` or the actor |
| `ai-workflow-unverified-reusable` | low | A remote reusable workflow receives a model API key, or `secrets: inherit` and its name suggests AI |

A step is an **AI step** when it uses a known AI action (`anthropics/claude-code-action`,
`openai/codex-action`, `google-github-actions/run-gemini-cli`, `actions/ai-inference`,
`leocder07/spectra`, PR-Agent, CodeRabbit), runs an AI CLI (`claude -p`, `codex exec`,
`gemini -p`, `aider -m`, `opencode run`, `gh copilot`, or calls the Anthropic or OpenAI
API), passes a model-provider secret such as `secrets.ANTHROPIC_API_KEY`, or uses a
local composite action (`uses: ./…`) that does any of these. Local reusable workflows
are resolved too.

## What it does not cover yet

The report lists known agent-config files that are present but not analysed, so a clean
result is never read as "all agent config is safe": `.claude/settings.json`, `.mcp.json`
and other MCP configs, `.claude-plugin/`, `.codex/config.toml`, `.vscode/tasks.json`,
`.devcontainer/devcontainer.json` and similar. Rules for these are planned; see
`docs/plans/2026-12-14-security-extensions-spec.md`.

Findings are pattern matches, not proof of exploitability. A rule can fire on a setup
that is safe by design (for example a triage bot with read-only tools); suppress those
with `.spectra-waivers.yml` once `ai-lint` findings join `spectra analyze` reports.

## References

- [PromptPwnd (Aikido, Dec 2025)](https://aikido.dev/blog/promptpwnd-github-actions-ai-agents)
- [GitInject (arXiv 2606.09935)](https://arxiv.org/abs/2606.09935)
- [Rules-file backdoor (Pillar Security)](https://pillar.security/blog/new-vulnerability-in-github-copilot-and-cursor-how-hackers-can-weaponize-code-agents)
- [GitHub Actions security hardening](https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions)
- [Trail of Bits agentic-actions-auditor](https://trailofbits.com/skills/agentic-actions-auditor/)
