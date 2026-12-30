# Spectra on Spectra

Spectra is set up to grade its own pull requests with its own GitHub Action,
so that maintainers find a broken Action before users do.

> **Status, December 2026:** the graded workflow is in place but has not graded
> a PR yet, because the repo has no `ANTHROPIC_API_KEY` secret. Until it does,
> the job passes without scanning. The keyless `ai-lint` workflow runs on every PR.

Workflow: [`.github/workflows/spectra-dogfood.yml`](../.github/workflows/spectra-dogfood.yml)

A second workflow, [`spectra-ai-lint.yml`](../.github/workflows/spectra-ai-lint.yml),
runs the Action in its keyless `ai-lint` mode on every PR, forks included. The
rest of this page is about the graded run, which needs an API key.

## What runs, and when

| Trigger | What happens |
|---|---|
| Non-draft PR to `main` that touches `src/`, `templates/`, `action.yml`, `pyproject.toml`, `.spectraignore` or the workflow itself | Quick-mode scan, grade posted as one PR comment that updates on every push, check fails on any critical finding |
| Docs-only PR | Skipped (no API spend) |
| Draft PR | Skipped until marked ready for review |
| PR from a fork | Skipped. GitHub does not give secrets to fork PRs on the `pull_request` event |
| PR opened by a bot (Renovate, Dependabot) | Skipped, to keep dependency bumps from costing money |
| "Run workflow" button (`workflow_dispatch`) | Scan of the chosen branch. Quick mode is on by default; untick it for a full run with the CritiqueAgent |

The job uses `uses: ./`, which is the `action.yml` in the PR's own
checkout. A PR that changes the Action is tested by its own change. The
Action installs the latest `spectra-ai` release from PyPI, so the scan
engine is the released one, not the PR's `src/`.

Every run uploads the full JSON report as the `spectra-report` artifact
(kept 14 days) and writes the grade to the run summary.

## One-time setup (maintainer)

1. Create an Anthropic API key at
   [console.anthropic.com](https://console.anthropic.com/settings/keys).
   A key in its own workspace with a monthly spend limit is the safest
   choice, because the limit caps what this workflow can spend.
2. In the repo: **Settings → Secrets and variables → Actions → New
   repository secret**. Name `ANTHROPIC_API_KEY`, value the key.
3. Open or update any PR that touches `src/`. The "Spectra on Spectra"
   check should appear and post a comment within about 10 minutes.

Until the secret exists, the job logs a notice and skips its steps, so it
never fails a PR because of missing setup.

Making the check required (branch protection) is optional. LLM findings
vary between runs, so start with it as an advisory check and only make it
required once a few weeks of runs show the critical gate is stable.

## Cost

Every run calls Anthropic's API and costs real money. The numbers below
are from earlier full-mode scans recorded in
[`docs/launch/leaderboard.md`](launch/leaderboard.md); quick mode skips
only the CritiqueAgent, so expect a similar order of cost.

- Spectra self-scan, full mode, v0.7.0: $6.62, 567 seconds.
- Other repos on the leaderboard: $2.61 to $9.02 per full scan.

What keeps spend down here: quick mode on PRs, path filters, skipping
drafts, forks and bots, and `cancel-in-progress` so a fast series of
pushes only pays for the last one. The runner is fresh on each run, so
Spectra's local cache does not carry over between runs.

## Why the repo has a `.spectraignore`

Spectra's pre-flight secret scan stops a run (SPEC-011) when it sees
credential-shaped strings. Spectra's own tests are full of fake AWS keys,
private keys and webhook URLs, because they test that scanner and the
report redactor. The first dogfood run without an ignore file stopped at
`SPEC-011: 48 secrets found in 9 files`.

[`.spectraignore`](../.spectraignore) lists exactly those 9 files: the
fixture-heavy tests and `.env.example`, whose key is a placeholder. The
rest of `tests/` is still analyzed. Add to that list only for fixtures,
never to hide a real finding.

## What dogfooding has caught so far

- **The Action never found its own report.** `spectra analyze` suffixes
  `--output` with the report classification, so `--output
  spectra-report.json` is written to `spectra-report-confidential.json`.
  The Action read the unsuffixed path, so the grade output was `N/A`, the
  PR comment step failed, and the SARIF upload was skipped. Fixed in
  `action.yml` in the same PR that added this workflow. Users on
  `leocder07/spectra@v1` get the fix when the `v1` tag is moved to a
  release that includes it.
- **The repo could not scan itself** without the `.spectraignore` above.

Add to this list as the workflow finds more.

## Run the same scan locally

```bash
pip install spectra-ai
export ANTHROPIC_API_KEY=sk-ant-...
spectra analyze . --quick --format json --output spectra-report.json --fail-on critical
# report: spectra-report-confidential.json
spectra render pr-comment spectra-report-confidential.json   # the PR comment body
```
