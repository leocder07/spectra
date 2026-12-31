# Spectra GitHub Action

Run Spectra on every pull request. 8 AI agents analyze your codebase across
6 dimensions — architecture, security, quality, documentation,
maintainability, performance — and post a single, idempotent PR comment
with the grade and top findings.

> **Spectra runs this Action on its own pull requests.** See
> [dogfooding.md](dogfooding.md) for the workflow, the secret it needs, and
> how fork PRs are handled. In short: on the `pull_request` event GitHub
> does not pass repository secrets to workflows from forks, so outside
> contributors cannot spend your key. The `if` line in the example skips the
> job for them; without it, the job fails for lack of a key.

## Quickstart

Add this to `.github/workflows/spectra.yml` in your repo:

```yaml
name: Spectra
on: pull_request
permissions: { contents: read, pull-requests: write }
jobs:
  spectra:
    # Fork PRs can't read your secrets, so skip them instead of failing.
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: leocder07/spectra@v1
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
```

That's it. Open a PR — Spectra will comment with a grade within ~3 minutes.

No API key? [`mode: ai-lint`](#check-ai-agents-in-ci-without-an-api-key) runs
offline checks and needs none.

## Required setup

For the default `analyze` mode:

1. Get an API key from [console.anthropic.com](https://console.anthropic.com).
2. In your repo, go to **Settings > Secrets and variables > Actions > New repository secret**.
3. Name: `ANTHROPIC_API_KEY`. Value: your key.

The Action does not store, log, or transmit the key anywhere except the
Anthropic API.

## Permissions

The workflow file MUST grant:

```yaml
permissions:
  contents: read         # to check out PR code
  pull-requests: write   # to post/update the comment
```

If you set `comment-on-pr: "false"` you can drop `pull-requests: write`.

## Inputs

| Name                | Required | Default  | Description                                                                                                      |
| ------------------- | -------- | -------- | ---------------------------------------------------------------------------------------------------------------- |
| `mode`              | no       | `analyze` | `analyze` grades the repo with 8 AI agents. `ai-lint` checks workflows and agent files offline, with no API key. |
| `anthropic-api-key` | for `analyze` | —   | Your Anthropic API key. Pass via `${{ secrets.ANTHROPIC_API_KEY }}`. Unused by `ai-lint`.                        |
| `path`              | no       | `.`      | Path or https URL to analyze. `.` analyzes the checked-out workspace directly (no re-clone).                     |
| `format`            | no       | `json`   | `json` (recommended for CI), `html`, or `sarif` (uploads to the Security tab — needs `security-events: write`).  |
| `quick-mode`        | no       | `false`  | When `true`, skip the CritiqueAgent stage. Roughly 3x faster, slightly less accurate.                            |
| `comment-on-pr`     | no       | `true`   | Post or update a PR comment with findings. No-op outside `pull_request` events and when `format` is not `json`.  |
| `python-version`    | no       | `3.12`   | Python version installed on the runner.                                                                          |
| `spectra-version`   | no       | (latest) | Pin a specific `spectra-ai` version (e.g. `0.1.0`).                                                              |
| `fail-on`           | no       | `critical` | Severity gate. Exit 1 when any finding sits at or above this level. One of `critical`, `high`, `medium`, `low`, `none`. |
| `min-score`         | no       | `0`      | Quality gate. Exit 1 when the overall weighted score (0-100) is below this floor. `0` disables it.              |
| `attest`            | no       | `false`  | When `true`, GitHub signs a statement of who made the report. See [Prove where a report came from](#prove-where-a-report-came-from). |

If two or more agents fail, the job fails whatever `fail-on` and `min-score`
say. If all of them fail, there is no report, grade or new PR comment. See
[SPEC-007](error-codes.md#spec-007).

## Outputs

| Name            | Description                                                       |
| --------------- | ----------------------------------------------------------------- |
| `grade`         | Letter grade — one of `A+` through `F`.                           |
| `score`         | Numeric score from 0 to 100.                                      |
| `findings-json` | Path on the runner to the report (use as artifact path).          |
| `attestation-url` | Page of the signed statement. Empty unless `attest` is `true`.  |

In `ai-lint` mode `grade` and `score` are empty.

## Comment behavior

The PR comment is **idempotent**. Spectra finds an existing comment by the
hidden marker `<!-- SPECTRA -->` and updates it in place rather than
spamming the timeline. Re-running the workflow on a new commit overwrites
the previous result.

<!-- TODO: screenshot of PR comment -->

## Recipes

### Quick mode for draft PRs

```yaml
- uses: leocder07/spectra@v1
  with:
    anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
    quick-mode: ${{ github.event.pull_request.draft }}
```

### Block PRs below a score threshold

`min-score` gates the build natively — no follow-up step needed:

```yaml
- uses: leocder07/spectra@v1
  with:
    anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
    min-score: 75   # exit 1 when the overall score is below 75
```

### Use a policy file

Commit `.spectra-policy.yml` to block severities, scores or
[rule names](rule-ids.md). On a pull request, the Action reads the policy and
`.spectra-approvers.yml` from the branch the pull request merges into, because
the pull request can edit its own copies. A policy change therefore applies
after it is merged. This needs `contents: read`.

Someone who can edit the workflow file can still change what runs. Protect
`.github/workflows/` with code owners.

The Action fails when `path` goes through a symlink, because a pull request
could point it at a folder with other rules. In a submodule, the policy also
comes from the base branch of your repository, not from the submodule.

To use another copy, set `SPECTRA_POLICY_FILE` and `SPECTRA_APPROVERS_FILE` in
the job's `env`.

### Check AI agents in CI without an API key

`mode: ai-lint` runs [`spectra ai-lint`](ai-lint.md). It looks for untrusted
issue, PR or comment text reaching an AI agent that holds secrets. It makes no
model call and needs no secret, so it also runs on pull requests from forks.

```yaml
jobs:
  ai-lint:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write   # only for format: sarif
    steps:
      - uses: actions/checkout@v4
      - uses: leocder07/spectra@v1
        with:
          mode: ai-lint
          format: sarif        # or json, the default
          fail-on: high
```

In this mode `path` must be the checked-out repository root, `format` is `json`
or `sarif`, `fail-on` works as usual, and `quick-mode`, `min-score` and
`comment-on-pr` have no effect.

### Send findings to the Security tab (SARIF)

```yaml
jobs:
  analyze:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write
    steps:
      - uses: actions/checkout@v4
      - uses: leocder07/spectra@v1
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          format: sarif
```

### Upload the JSON report as an artifact

```yaml
- uses: leocder07/spectra@v1
  id: spectra
  with:
    anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}

- uses: actions/upload-artifact@v4
  with:
    name: spectra-report
    path: ${{ steps.spectra.outputs.findings-json }}
```

### Prove where a report came from

Spectra signs reports with a key from the system keyring. CI runners rarely have
one, so their reports carry no receipt. With `attest: "true"`, GitHub signs a
statement about the report file instead: which repository, commit and workflow
made it.

```yaml
on:
  push:
    branches: [main]

permissions:
  contents: read
  id-token: write       # lets the job prove its identity
  attestations: write   # stores the signed statement

jobs:
  spectra:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: leocder07/spectra@v1
        id: spectra
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          attest: "true"
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: spectra-report
          path: ${{ steps.spectra.outputs.findings-json }}
```

Anyone who has the file and can read the repository can check it with the
[GitHub CLI](https://cli.github.com/):

```bash
gh attestation verify spectra-report-confidential.json \
  --repo acme/api \
  --signer-workflow acme/api/.github/workflows/spectra.yml \
  --source-ref refs/heads/main
```

Name the workflow and the branch. With `--repo` alone, a statement from any
workflow on any branch of that repository passes. Changing one byte of the file
makes the check fail.

Know before you turn it on:

- **Public repositories:** the statement goes into a public log that cannot be
  deleted from. It holds the file name, the file's hash, and the repository,
  commit and workflow. It does not hold the report.
- **Private and internal repositories** need GitHub Enterprise Cloud. Elsewhere
  the step fails.
- **Pull requests:** jobs for pull requests from forks don't get the permissions,
  so the step fails there. If your workflow also runs on pull requests, use
  `attest: ${{ github.event_name != 'pull_request' }}`.
- It proves where the file was made, not that the findings are right. People who
  can edit the workflow can also make it sign another file.

`spectra verify` checks Spectra's own receipts, not these statements.

## Cost

A typical analysis uses 400K-700K Anthropic tokens — all 8 agents are now
on Opus 4.7 (no Sonnet routing as of v0.4.0). Budget roughly $5-10 per PR
on a medium repo (the v0.6.0 self-scan came in at $5.99 / 244s wall on
458K tokens). Use `quick-mode: "true"` to skip the CritiqueAgent stage
and save ~25-40s per run, or set `fail-on: high` (or stricter) to gate
the build on severity rather than absolute score. For a hard dollar cap,
use an API key from an Anthropic workspace with a spend limit. The Action has
no input for the CLI's `--max-cost-usd` flag.

## Troubleshooting

- **Comment not posted** — check that the workflow grants
  `pull-requests: write` and that the secret name is exactly
  `ANTHROPIC_API_KEY`.
- **`SPEC-011: N secrets found`** — the pre-flight secret scan found
  credential-shaped strings and stopped before any API call. If they are
  test fixtures or placeholders, list those files in a root
  `.spectraignore` (same syntax as `.gitignore`). This repo's own
  [`.spectraignore`](../.spectraignore) is an example. If they are real,
  rotate them first.
- **Grade shows `N/A`** — the report file was not written. Check the
  "Run Spectra" step log for the `✗` line. Older versions of this Action
  read `spectra-report.json`, while the CLI (since the report
  classification change) writes `spectra-report-confidential.json`, so
  the grade, comment and SARIF upload were silently skipped. Use a ref
  of the Action that includes the fix.
- **Timeout** — the default runner timeout is 15 minutes. Public repos
  with very large codebases may need `quick-mode: "true"`.

## Source

- Action manifest: [`action.yml`](../action.yml)
- This repo's keyless check: [`.github/workflows/spectra-ai-lint.yml`](../.github/workflows/spectra-ai-lint.yml)
- This repo's own consumer: [`.github/workflows/spectra-dogfood.yml`](../.github/workflows/spectra-dogfood.yml)
