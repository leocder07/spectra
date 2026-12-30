<div align="center">

# SPECTRA

### The full spectrum of your codebase

**8 AI agents grade your whole repository on architecture, security, quality, docs, maintainability and performance, then gate your pull requests on the result.**

[![CI](https://github.com/leocder07/spectra/actions/workflows/ci.yml/badge.svg)](https://github.com/leocder07/spectra/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/spectra-ai?color=7C3AED)](https://pypi.org/project/spectra-ai/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-7C3AED)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-F59E0B)](LICENSE)

[Use case](#what-spectra-is-for) · [Quickstart](#quickstart) · [GitHub Action](#gate-pull-requests-with-the-github-action) · [Results](#results-on-real-repos) · [Docs](#documentation)

</div>

---

## What Spectra is for

Linters and diff reviewers look at the lines that changed. They don't tell you whether the repository as a whole is getting better or worse. Spectra does that one job: it reads the entire repo and gives it a graded scorecard you can act on.

Use it to:

- **Gate pull requests.** Run Spectra in CI. It posts one PR comment with the grade and the top findings, and fails the check when a critical finding shows up or the score drops below your floor.
- **Audit a repo before you depend on it.** Before a release, before adopting a library, or before a due-diligence review, get a six-dimension report with file-and-line findings in one run.

How it works in one paragraph: a planner agent reads the file tree (never the code) and splits the work. Six specialist agents (architecture, security, quality, documentation, dependencies, performance) analyze the code in parallel. A critic agent re-checks every finding and drops the ones it can't support. You get a weighted A+ to F score, a self-contained HTML report, and JSON or SARIF for CI. All agents run on Claude Opus 4.7.

> **Findings are heuristic.** Spectra uses LLM agents. Treat its output as a fast, directional signal and verify findings before you rely on them, especially for compliance or audit work. Pair it with deterministic SAST tools and a human reviewer. The same notice ships in every report ([source](src/spectra/entities/disclaimer.py)).

---

## Quickstart

You need Python 3.12+ and an [Anthropic API key](https://console.anthropic.com/settings/keys).

```bash
pip install spectra-ai
export ANTHROPIC_API_KEY=sk-ant-...
spectra analyze https://github.com/your/repo        # or a local path: spectra analyze .
```

When it finishes, open `spectra-report-confidential.html`. That file name carries the report classification; use `--classification public` for a redacted, shareable summary.

**Time and cost.** A full run takes about 5 to 10 minutes and costs a few dollars in Anthropic API usage, which goes to your own Anthropic account. On the recorded [leaderboard runs](docs/launch/leaderboard.md) it was $2.61 to $9.02 and 388 to 604 seconds per repo. `--quick` skips the critic pass. `--max-cost-usd 5` skips any agent that would take the run past an estimated $5, and you get a partial report. The estimate can be slightly off.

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

Then add `ANTHROPIC_API_KEY` under **Settings → Secrets and variables → Actions**. GitHub doesn't pass secrets to workflows from fork PRs, so outside contributors can't spend your key.

The comment updates in place on every push instead of piling up. Set `format: sarif` and grant `security-events: write` to send findings to the Security tab instead. All inputs, outputs and recipes: [docs/github-action.md](docs/github-action.md).

**No API key?** Set `mode: ai-lint` to check your workflows and agent files for untrusted text reaching AI agents. It makes no model call, needs no secret and runs on fork PRs. There is a pre-commit hook too: [docs/ai-lint.md](docs/ai-lint.md).

**Spectra runs this Action on its own PRs.** The workflow, the secret it needs, and what it has caught so far are in [docs/dogfooding.md](docs/dogfooding.md).

---

## Demo

<!-- DEMO GIF: record a real run as described in docs/demo/README.md, then uncomment
     the line below. Don't embed a recording that wasn't made from a real run. -->
<!-- ![Spectra analyzing a repository (sped up)](docs/demo/spectra-demo.gif) -->

A terminal recording is on the way ([recording plan](docs/demo/README.md)). Until then, browse real reports. Each one is a single HTML file that works offline:

- [Spectra on itself](examples/spectra-self-report.html)
- [FastAPI](examples/fastapi-report.html) · [Flask](examples/flask-report.html) · [Django](examples/django-report.html) · [Express](examples/express-full-report.html)

GitHub shows HTML files as source. Download one, or clone the repo, and open it in a browser.

---

## What you get

- **A weighted scorecard.** Six dimension scores and an overall grade. Weights: architecture 25%, security 25%, quality 20%, documentation 10%, maintainability 10%, performance 10%.
- **Findings you can act on.** Each finding has a severity, a file and line, an explanation and a suggested fix. The critic pass removes findings it can't back up.
- **Reports for people and for CI.** A self-contained HTML report with charts and file hotspots, plus JSON and SARIF.
- **CI gates.** `--fail-on <severity>` and `--min-score <n>` set the exit code, so a pipeline can block a merge.
- **Cost controls.** Every report shows tokens and dollars spent. `--max-cost-usd` and `--max-cost-per-hour` skip agents that would not fit the budget. You get a partial report and exit code 1 (based on estimates, not an exact limit).
- **An incremental cache.** Re-running on an unchanged repo is fast, because only changed files are re-analyzed. Manage it with `spectra cache stats | clear | prune`.
- **Signed reports.** JSON reports carry an Ed25519 receipt; check one with `spectra verify`.
- **Pre-flight secret scan.** Spectra stops before any API call if it finds credential-shaped strings (SPEC-011). Exclude fixture files with a `.spectraignore`.
- **Memory across scans** (v0.9.1+). Each scan records what it found, and the next scan reads that context. See [docs/memory.md](docs/memory.md).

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

LLM grades vary a little between runs, so read a few points of difference as a tie.

---

## How Spectra compares

Spectra grades the repository; diff reviewers comment on the change. They work well together.

| | **Spectra** | Diff reviewers (CodeRabbit, Greptile, Copilot review) | SonarQube |
|---|:---:|:---:|:---:|
| One graded report across six dimensions | ✓ | — | ✓ (rule-based) |
| Several specialist LLM agents plus a critic pass | ✓ | — | — |
| Inline comments on diff lines | — | ✓ | ✓ |
| IDE plugin | — | ✓ | ✓ |
| SARIF for the GitHub Security tab | ✓ | varies | ✓ |
| Signed report receipt | ✓ | — | — |
| Pricing | Your own API usage, per run | Per-seat SaaS | Free tier, paid, self-host |
| Open source | ✓ (MIT) | — | Community edition |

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
| Verifying release provenance and signatures | [docs/verifying-releases.md](docs/verifying-releases.md) |
| Glossary of capability, SPEC and ADR numbers | [docs/glossary.md](docs/glossary.md) |
| Changelog | [CHANGELOG.md](CHANGELOG.md) |

### Privacy

Spectra runs on your machine or your CI runner. The only outbound data flow by default is to Anthropic's API, under your own Anthropic agreement. The opt-in `--check-deps` flag also sends dependency names and versions to OSV.dev. For procurement and legal review there is a template [Data Processing Addendum](docs/legal/DPA.md), a [sub-processor list](docs/legal/SUBPROCESSORS.md) and a [data flow diagram](docs/legal/DATA_FLOW.md). Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

---

## Contributing

```bash
git clone https://github.com/leocder07/spectra.git
cd spectra
pip install -e ".[dev]"
pytest tests/
ruff check src/ tests/ && mypy src/
```

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. The codebase follows Clean Architecture, and the dependency rule is enforced in review.

---

<div align="center">

Built with Claude Opus 4.7 and Claude Code. Originally prototyped at the Anthropic Build with Claude Hackathon (2025).

**MIT License** · [Repository](https://github.com/leocder07/spectra)

</div>
