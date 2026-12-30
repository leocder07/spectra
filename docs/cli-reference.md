# CLI reference

> Moved from the top-level README. Run `spectra --help` and `spectra <command> --help` for the authoritative list of flags in your installed version.

Two top-level commands: `spectra analyze` and `spectra cache`.

## `spectra analyze`

```bash
spectra analyze <repo-url-or-path> [flags]
```

The argument can be an HTTPS Git URL, a local path, or `.` for the current working tree (no clone).

| Flag | Default | Purpose |
|------|---------|---------|
| `--quick` | off | Skip the CritiqueAgent pass (saves ~40s, keeps false positives) |
| `--format` | `html` | Output format: `html`, `json`, or `sarif` |
| `--output` | `spectra-report.html` | Custom report path |
| `--min-score` | none | Quality gate — exit 1 if overall score is below this number |
| `--fail-on` | none | Severity gate — exit 1 when any finding is at or above `critical\|high\|medium\|low\|none` (v0.6.0) |
| `--force` | off | Bypass cache, force a fresh analysis |
| `--no-cache` | off | Disable cache reads and writes for this run |
| `--no-gitignore` | off | Do not honor `.gitignore` (`.spectraignore` is still applied) |
| `--allow-secrets` | off | Continue past pre-flight secret detection (logs WARN) |
| `--max-cost-usd` | none | Per-run cost cap. Agents that do not fit are skipped: partial report, exit 1 ([SPEC-014](error-codes.md#spec-014)) |
| `--max-cost-per-hour` | none | Same, over all runs in the last hour that set this flag |
| `--audit-sink` | `stdout` | Where audit events go: `stdout`, `file:<path>`, or `otlp:<url>` (v0.6.0) |
| `--classification` | `confidential` | Report mode: `confidential` (watermarked, full) or `public` (redacted summary) (v0.6.0) |
| `--memory-dir` | `$XDG_DATA_HOME/spectra/memory` | Per-repo memory dir; `SPECTRA_MEMORY_DIR` env override (v0.9.1) |
| `--no-memory` | off | Skip the memory port — no ADR ingest, no Stage-2 read, no Stage-6 deposit (v0.9.1) |

## Pre-flight: secret scan + workspace filtering

Spectra runs a fast pre-flight stage between INGEST and PLAN that:

1. **Honors `.gitignore`** (root + every nested `.gitignore`) so excluded files
   never reach a prompt or cache key. Use `--no-gitignore` to opt out.
2. **Honors `.spectraignore`** — same `gitwildmatch` syntax — for Spectra-only
   exclusions you don't want polluting your `.gitignore`. Always applied.
3. **Scans for hard-coded secrets** with a curated regex list (AWS keys,
   GitHub PATs, Anthropic keys, bearer tokens, Slack webhooks, RSA/OpenSSH
   private keys, plus an `.env*` heuristic). On detection, fails with
   `SPEC-011` listing every match. Override with `--allow-secrets` (CI-safe;
   the run continues but every finding is logged at WARN).

Example `.spectraignore`:

```
# Generated client SDKs we don't author
clients/generated/
# Vendored protobuf stubs
**/proto/*_pb2.py
# Large fixtures
tests/fixtures/large_repo/
```

## Per-agent model + effort

Override the default Claude Opus 5.5 wiring per agent role.

```bash
# Run all 6 specialists on Sonnet 4.6 (cheaper, slightly less accurate)
spectra analyze <repo> --model claude-sonnet-4-6

# Bump security agent's effort to max while keeping others at medium
spectra analyze <repo> --security-effort max

# Use Haiku for documentation only (it's cheap and docs don't need much reasoning)
spectra analyze <repo> --documentation-model claude-haiku-4-5

# Power-user JSON override
spectra analyze <repo> \
  --model-overrides '{"security":"claude-opus-5-6","documentation":"claude-haiku-4-5"}' \
  --effort-overrides '{"security":"max"}'
```

| Flag | Default | Allowed |
|---|---|---|
| `--model` | `claude-opus-5-5` (specialists) | `claude-opus-5-5`, `claude-opus-5-6`, `claude-opus-4-7`, `claude-opus-4-6`, `claude-sonnet-4-6`, `claude-haiku-4-5` |
| `--effort` | `medium` (specialists, critique), `low` (meta) | `low`, `medium`, `high`, `xhigh`, `max` |
| `--<role>-model` | inherits `--model` | same as above |
| `--<role>-effort` | inherits `--effort` | same as above |

Roles: `meta`, `architecture`, `security`, `quality`, `documentation`, `dependency`, `performance`, `critique`.

**Constraints:** `xhigh` effort needs Opus 5.6, 5.5 or 4.7. `max` needs any Opus model. Haiku 4.5 has
no effort setting: `low`, `medium` and `high` are accepted but ignored, and `xhigh` and `max`
are rejected.

**Older models keep their old effort.** If you pick an older model and set no
effort, specialists run at `xhigh` on `claude-opus-4-7` and `high` on the
others, critique at `high` and meta at `medium`, as before Opus 5.5 became the
default. To get the previous setup back for all eight agents:

```bash
spectra analyze <repo> --model claude-opus-4-7 \
  --meta-model claude-opus-4-7 --critique-model claude-opus-4-7
```

**Opus 5.6 needs 30-day data retention.** Anthropic rejects
`claude-opus-5-6` requests from zero-data-retention organizations unless it
has approved them for that model. `claude-opus-5-5` has no such requirement.

JSON overrides win over per-flag overrides when both are present.

## `spectra cache`

Spectra writes a SQLite cache to `${XDG_CACHE_HOME:-~/.cache}/spectra/$UID/cache.db` (WAL mode). Every row carries an HMAC for integrity. Five subcommands manage it:

> **At-rest encryption is optional.** The default install uses plain SQLite
> plus the per-row HMAC, and prints one WARN at startup. To encrypt cache
> contents with SQLCipher (AES-256), install the extra:
> `pip install "spectra-ai[encryption]"`. It pulls `pysqlcipher3`, which
> builds against `libsqlcipher`: run `brew install sqlcipher` on macOS or
> `apt-get install libsqlcipher-dev` on Debian/Ubuntu first.

| Subcommand | What it does |
|------------|--------------|
| `spectra cache stats` | Show entry count, on-disk size, per-dimension hit rate (rolling last 100 lookups) |
| `spectra cache clear` | Drop all cache entries (full reset) |
| `spectra cache prune` | Physically delete stale rows that no current key matches — safe to run anytime |
| `spectra cache doctor` | Verify per-row HMAC integrity, encryption status, keyring backend (v0.5.0+) |
| `spectra cache shred [-y]` | Overwrite cache.db (and WAL/SHM siblings) with random bytes (3 passes) then delete; also drops the per-user keyring entry (v0.6.0) |

Cache I/O failures are never fatal — the pipeline degrades to no-cache for the rest of the run (see SPEC-010).

## Error codes

Every fallible operation in Spectra raises a typed `SpectraError` — `SPEC-001` through `SPEC-014`. The full reference (when each fires, what to do, retryable yes/no, max retries) lives in [`docs/error-codes.md`](error-codes.md). The CLI surfaces the code in every brand-voice ✗ message so CI logs are searchable.
