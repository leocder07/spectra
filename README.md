<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/header-dark.svg">
    <img src="docs/assets/header-light.svg" width="880" alt="Spectra: the full spectrum of your codebase. Your code goes in, and six graded dimensions come out: architecture 25%, security 25%, quality 20%, documentation 10%, maintainability 10%, performance 10%.">
  </picture>
</h1>

**8 AI agents grade your repository from A+ to F on six dimensions, and can block a pull request that drops below your bar.**

[![CI](https://github.com/leocder07/spectra/actions/workflows/ci.yml/badge.svg)](https://github.com/leocder07/spectra/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/spectra-ai?color=7C3AED)](https://pypi.org/project/spectra-ai/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-7C3AED)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-F59E0B)](LICENSE)

[Quickstart](#quickstart) · [GitHub Action](#gate-pull-requests-with-the-github-action) · [Results](#results-on-real-repos) · [Docs](#documentation) · [Contribute](#contributing)

</div>

Linters and diff reviewers look at the lines that changed. They don't tell you whether the repository as a whole is getting better or worse. Spectra grades the repo itself: it maps the full file tree, reads the key source files, and gives you one scorecard, with the location and a suggested fix for each finding.

- **Gate pull requests.** Run it in CI. It comments the grade and the top findings on the PR, and fails the check on a critical finding or a score below your floor.
- **Audit a repo before you depend on it.** Get a six-dimension report before a release or before you adopt a library.
- **Check your AI agents for free.** `spectra ai-lint` finds places in your GitHub workflows where untrusted text can reach an AI agent. It needs no API key and makes no network calls.

<div align="center">
  <img src="docs/assets/report.png" width="820" alt="Top of a Spectra HTML report: grade A, 92 out of 100, a score for each of the six dimensions, 55 findings split by severity, and the first thing to fix with its file and line.">

<sub>Spectra's report on its own code (v0.7.0 scan) · [All recorded runs](docs/launch/leaderboard.md)</sub>

</div>

<div align="center">
  <img src="docs/demo/spectra-demo.gif" width="820" alt="Terminal recording, sped up: Spectra clones p-limit, plans the scan, runs six specialist agents, and prints a scorecard with grade A, 93 out of 100, 52 findings, 294 seconds and $1.42.">

<sub>A real `--quick` scan of p-limit with v0.9.5, sped up: it took 294 seconds and cost $1.42. The run had a cost cap, which makes the agents run one at a time. · [How it was recorded](docs/demo/README.md)</sub>

</div>

---

## Quickstart

You need Python 3.12 or newer.

```bash
pip install spectra-ai
```

**Try it without an API key.** This checks the workflows and agent files in the current repo, offline:

```bash
spectra ai-lint .
```

**Grade a repository.** This needs an [Anthropic API key](https://console.anthropic.com/settings/keys):

```bash
export ANTHROPIC_API_KEY=sk-ant-...
spectra analyze https://github.com/your/repo        # or a local path: spectra analyze .
```

When it finishes, open `spectra-report-confidential.html`. That file name carries the report classification; use `--classification public` for a redacted, shareable summary.

**Time and cost.** A full run takes about 5 to 10 minutes and costs a few dollars in Anthropic API usage, which goes to your own Anthropic account. On the recorded [leaderboard runs](docs/launch/leaderboard.md) it was $2.61 to $9.02 and 388 to 604 seconds per repo. `--quick` skips the critic pass. `--max-cost-usd 5` skips any agent that would take the run past an estimated $5, and you get a partial report. The estimate can be slightly off, so for a hard limit, use an API key from an Anthropic workspace with a spend limit. In 0.9.6 and older, a normal run ignores this limit.

Useful variations:

```bash
spectra analyze . --quick                          # skip the critic pass
spectra analyze . --format json -o report.json     # machine-readable (writes report-confidential.json)
spectra analyze . --format sarif -o report.sarif   # for GitHub code scanning
spectra analyze . --fail-on high --min-score 75    # exit 1 on any high finding or a score under 75
```

Full flag list: [docs/cli-reference.md](docs/cli-reference.md).

---

## Gate pull requests with the GitHub Action

Add `.github/workflows/spectra.yml`:

```yaml
name: Spectra
on:
  pull_request:
    branches: [main]
jobs:
  spectra:
    # Fork PRs can't read your secrets, so skip them instead of failing.
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write   # post the grade as a PR comment
    steps:
      - uses: actions/checkout@v4
      - uses: leocder07/spectra@v1
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          fail-on: critical    # default: fail on any critical finding
          min-score: 70        # optional: fail below 70/100
```

Then add `ANTHROPIC_API_KEY` under **Settings → Secrets and variables → Actions**. GitHub doesn't pass secrets to workflows from fork PRs, so outside contributors can't spend your key, and the `if` line skips the job for them.

The comment updates in place on every push instead of piling up. Set `format: sarif` and grant `security-events: write` to send findings to the Security tab instead. All inputs, outputs and recipes: [docs/github-action.md](docs/github-action.md).

**No API key?** Set `mode: ai-lint` to check your workflows and agent files for untrusted text reaching AI agents. It makes no model call and needs no secret, so it can run on fork PRs too: leave out the `if` line above, or copy the [ready-made workflow](docs/ai-lint.md#run-it-in-ci-without-an-api-key). There is a pre-commit hook too: [docs/ai-lint.md](docs/ai-lint.md).

This repo runs the `ai-lint` mode on its own pull requests. The graded mode is [set up here too](docs/dogfooding.md), but is waiting for an API key.

---

## How it works

A planner agent reads the file tree (never the code) and splits the work. Six specialist agents (architecture, security, quality, documentation, dependencies, performance) analyze the code in parallel. A critic agent then reviews the list of findings, and can reject one or change its severity. It works from the findings, not from the source code, so check a finding yourself before you act on it. You get a weighted A+ to F score, an HTML report, and JSON or SARIF for CI. All agents run on Claude Opus 4.7.

**What the agents read.** Every run covers the full file tree, but not every file's contents. Spectra picks up to 20 files, 100,000 tokens in total: the main README first, then entry points, then manifests such as `pyproject.toml`, then up to 5 shell scripts, Dockerfiles and CI files, then the rest of the source. For code, it reads Python, JavaScript, TypeScript, Go, Rust, Java and Ruby. On a large repo, treat the grade as a reading of its core files, not of every line.

**What you get from a run:**

- **A weighted scorecard.** Six dimension scores and an overall grade.
- **Reports for people and for CI.** One HTML file with charts, plus JSON and SARIF.
- **CI gates.** `--fail-on <severity>` and `--min-score <n>` set the exit code, so a pipeline can block a merge.
- **Cost controls.** Every report shows the tokens used and the estimated cost in dollars. `--max-cost-usd` and `--max-cost-per-hour` skip agents that would not fit the budget. You then get a partial report and exit code 1.

<details>
<summary><b>More: caching, signed reports, secret scan, memory</b></summary>
<br>

- **Incremental cache.** Spectra reuses results for the parts of a repo that haven't changed. Manage it with `spectra cache stats | clear | prune`.
- **Signed reports.** JSON reports carry an Ed25519 receipt when the machine has a working system keyring. Many CI runners don't, and the report is then unsigned. Check one with `spectra verify`.
- **Pre-flight secret scan.** Spectra stops before any API call if it finds credential-shaped strings (SPEC-011). Exclude fixture files with a `.spectraignore`.
- **Memory across scans.** Each scan records what it found, and the next scan reads that context. See [docs/memory.md](docs/memory.md).

</details>

### Disclaimer

> **Findings are heuristic.** Spectra uses LLM agents. Treat its output as a fast, directional signal and verify findings before you rely on them, especially for compliance or audit work. Pair it with deterministic SAST tools and a human reviewer. The same notice ships in every report ([source](src/spectra/entities/disclaimer.py)).

Spectra is alpha software (0.9.x). Scoring and flags can still change between releases, and the [changelog](CHANGELOG.md) says when they do.

### When to use something else

- **You want comments on the lines a PR changed.** Use a diff reviewer. Spectra grades the repository, so the two work well together.
- **You need the same result on every run.** Use a rule-based tool such as SonarQube, Semgrep or CodeQL. LLM grades vary a little between runs.
- **You can't send source code to a model provider.** Only `spectra ai-lint` runs fully offline.

---

## Results on real repos

One full-mode run per repo, real API spend, recorded in the [leaderboard](docs/launch/leaderboard.md) with per-dimension scores and the public-mode JSON for each run.

| Repo | Grade | Findings | Critical | High | Cost |
|---|:---:|---:|---:|---:|---:|
| [`fastapi/fastapi`](https://github.com/fastapi/fastapi) | **A (92)** | 44 | 0 | 3 | $2.61 |
| [`leocder07/spectra`](https://github.com/leocder07/spectra) (self-scan, v0.7.0) | **A (92)** | 55 | 0 | 0 | $6.62 |
| [`encode/httpx`](https://github.com/encode/httpx) | **B+ (85)** | 67 | 0 | 0 | $6.77 |
| [`Aider-AI/aider`](https://github.com/Aider-AI/aider) | **B- (79)** | 49 | 0 | 5 | $6.16 |
| [`simonw/llm`](https://github.com/simonw/llm) | **B- (77)** | 57 | 0 | 8 | $9.02 |

All five were scored by v0.7.0. [Scoring changed in v0.9.4](CHANGELOG.md), so a new run can give a different grade. LLM grades also vary between runs: read a gap of 5 points or less as a tie.

---

## Documentation

| Topic | Where |
|---|---|
| Getting started, step by step | [docs/guides/getting-started.md](docs/guides/getting-started.md) |
| GitHub Action reference | [docs/github-action.md](docs/github-action.md) |
| How Spectra runs on its own PRs | [docs/dogfooding.md](docs/dogfooding.md) |
| CLI reference (models, effort, cache, pre-flight) | [docs/cli-reference.md](docs/cli-reference.md) |
| Pipeline, agents, scoring, architecture | [docs/how-it-works.md](docs/how-it-works.md) |
| Memory across scans | [docs/memory.md](docs/memory.md) |
| Dependency vulnerability check (`--check-deps`, opt-in) | [docs/dependency-check.md](docs/dependency-check.md) |
| Error codes SPEC-001 to SPEC-015 | [docs/error-codes.md](docs/error-codes.md) |
| Report format, receipts, policy and waiver files | [docs/protocol.md](docs/protocol.md) |
| Verifying release provenance and signatures | [docs/verifying-releases.md](docs/verifying-releases.md) |
| Glossary of capability, SPEC and ADR numbers | [docs/glossary.md](docs/glossary.md) |
| Changelog | [CHANGELOG.md](CHANGELOG.md) |

### Privacy

Spectra runs on your machine or your CI runner. By default, the code it reads is sent only to Anthropic's API, under your own Anthropic agreement. Optional features such as a remote cache, tracing or webhooks send data where you point them. The opt-in `--check-deps` flag sends dependency names and versions to OSV.dev. Opening an HTML report loads fonts from Google, and a diagram library from jsDelivr if a finding contains a diagram. For procurement and legal review there is a template [Data Processing Addendum](docs/legal/DPA.md), a [sub-processor list](docs/legal/SUBPROCESSORS.md) and a [data flow diagram](docs/legal/DATA_FLOW.md). Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

---

## Contributing

Bug reports, wrong findings, docs fixes and code are all welcome. You don't need an API key to work on Spectra: the tests and the grading evals run without one.

- **A finding was wrong?** [Report it](https://github.com/leocder07/spectra/issues/new?template=wrong_finding.yml). These reports are how the grading gets better.
- **Something broke, or you have an idea?** [Open an issue](https://github.com/leocder07/spectra/issues/new/choose).
- **Want to write code?** Look for [`good first issue`](https://github.com/leocder07/spectra/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) and [`help wanted`](https://github.com/leocder07/spectra/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22), then follow [CONTRIBUTING.md](CONTRIBUTING.md).

```bash
git clone https://github.com/leocder07/spectra.git
cd spectra
pip install -e ".[dev]"
pytest tests/
```

Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately, as described in [SECURITY.md](SECURITY.md).

---

<div align="center">

[MIT License](LICENSE) · Built with Claude and Claude Code · First prototyped at the Anthropic Build with Claude Hackathon

</div>
