# Spectra's protocol

This page describes the data that Spectra's parts exchange, and the files that
other tools can read or write. It covers what the code does today.

| Exchange | Format | Checked by |
|---|---|---|
| Planner to specialists | JSON plan: files and concerns for each agent | Required keys |
| Repository to agents | Text between markers with a random token | The critique agent looks for injected instructions |
| Specialist to pipeline | JSON with a `findings` list | A `Finding` model, before merging |
| Critique agent to pipeline | JSON verdict: rejected ids, new severities, injection alerts | Read field by field; an unreadable verdict changes nothing |
| Spectra to your tools | JSON report, SARIF 2.1.0 or HTML | [JSON Schema](schemas/report-1.1.schema.json) for the JSON report |
| Report to verifier | Ed25519 receipt inside the JSON report | `spectra verify` |
| Your team to Spectra | Policy, waiver and approver files (YAML) | Data models; waivers also need a valid signature |

## Agent messages

**Planner.** It gets the file tree, never file contents. Its answer needs
`repo_language`, `focus_areas` and `token_allocation`.

**Specialists.** Each one gets the file tree, its part of the plan and a selection
of source files. Repository content sits between
`<<<SPECTRA-DATA-{token}>>>` and `<<<END-SPECTRA-DATA-{token}>>>`. The token is
random for each call, so a file cannot contain the closing marker in advance.

The answer must hold a `findings` list. Then:

- An answer without a list, or with only broken entries, fails that agent
  ([SPEC-005](error-codes.md#spec-005)). One broken entry is dropped on its own.
- Findings with a confidence below 0.7 are dropped.
- `rule_id` must be a [known name](rule-ids.md) for that dimension. Any other
  name becomes empty.
- Spectra sets `id`, `dimension` and `agent_role` itself. An agent cannot choose them.
- A finding about a file that is not in the repository is removed.

**Critique agent.** It gets the findings and a list of files that contain known
injection phrases, not the source code. It can reject a finding, change its
severity, or report a prompt injection, which sets `is_compromised`. If it fails or
its verdict cannot be read, the findings stay as they were and `validation_status`
says that the check was skipped.

The score comes from the findings by a fixed formula. Agents do not set it.

## The JSON report

`spectra analyze <repo> --format json` writes it. `format_version` is the version of
this format, not of Spectra. Reports without the field come from before format 1.0.

Fields to rely on:

| Field | Meaning |
|---|---|
| `score_card` | Overall and per-dimension score and grade |
| `findings` | The findings. Empty in a public report |
| `validation_status` | `validated`, or why the critique did not check this report |
| `is_degraded`, `degraded_dimensions` | Whether dimensions are missing from the grade |
| `is_compromised` | `true` when a prompt injection was reported. Do not trust the grade |
| `cost_stop` | Set when a cost limit left agents out |
| `ai_lint` | Findings of the fixed AI-workflow rules. They do not change the score. `null` means the check did not run, or the report is public |
| `dependency_audit` | Known vulnerabilities in locked dependencies, from [`--check-deps`](dependency-check.md). They do not change the score. `null` means the check did not run, or the report is public. New in 1.1 |
| `scan_record` | What was scanned, and by what. See [below](#the-scan-record) |
| `receipt` | The signature, or `null` when none could be made |

In a finding:

- `id` is only valid inside one report. Do not use it to follow a problem over time.
- `finding_signature` is a hash of the file path, `rule_id` and severity. It is the
  value waivers match on. It is **not unique**: two findings of one rule and
  severity in one file share it.
- `validated_by_critique` says that the critique agent confirmed the finding or changed
  its severity. `false` means the agent did not name it, not that it is wrong.

### The scan record

| Field | Meaning |
|---|---|
| `commit` | The commit that was checked out when the scan started. `null` when git could not name it |
| `files_match_commit` | `true`: every scanned file is the committed one (line endings aside), none is missing, and the agents were given that same text. `false`: something differs, so the commit alone does not describe the scan. `null`: Spectra could not tell, for example with Git LFS files or submodules |
| `spectra_version` | The version that wrote the report |
| `agents` | For each agent whose answer is part of the report: `role`, `model`, `effort` and `prompt_hash`, a hash of its fixed instructions |

On a GitHub pull request the commit is usually the temporary merge commit that
`actions/checkout` creates, not the last commit of the branch.

An answer can come from the cache of an earlier scan. That only happens when the
files, models, effort levels and Spectra version are the same, so the record holds
for it too.

### Reading a report safely

1. Check that `format_version` starts with `1.`, and ignore fields you don't know.
2. Check `is_compromised`, `is_degraded` and `validation_status` before the grade.
   To tie the grade to a commit, `files_match_commit` must be `true`.
3. If the report came from someone else, run `spectra verify`.

### Changing the report format

- A new field raises the second number: 1.0 to 1.1.
- A removed, renamed or retyped field, or a new meaning for an old one, raises the
  first: 1.0 to 2.0.
- A new allowed value, such as another agent name, counts as a new field.

Raise `REPORT_FORMAT_VERSION` in `src/spectra/adapters/json_report.py` and run
`python scripts/report_schema.py`. A released schema file is never edited: a new
version gets a new file. A test fails when the schema and the code differ.

## Receipts

A receipt holds the scan id, the time, the Spectra version, a hash of the
repository URL or path, a hash of the score card, a hash of the report, and the
fingerprint of the public key. The Ed25519 signature covers all of these.

Hashes and signatures are made over JSON with sorted keys, no spaces, and non-ASCII
characters escaped, encoded as UTF-8. The report hash is 32-byte BLAKE2b over every
top-level field except `receipt` and `disclaimer`. This includes fields the verifier
does not know, so older versions can verify newer reports.

`spectra verify report.json --key signer.pub` checks the signature, the key
fingerprint and both hashes. Receipts from v0.9.6 and earlier cover the score card
only, and the command says so.

A valid receipt proves that the holder of the key signed this report and that nobody
changed it since. It does not prove:

- **who holds the key.** Each machine makes its own key, so get the public key from
  the signer in a way you trust.
- **that the commit is real.** The scan record says which commit the signer's machine
  had checked out. Compare it with the repository yourself.
- **that the findings are right.**

A machine without a system keyring, such as most CI runners, writes a report without
a receipt.

## Policy, waivers and approvers

| File | Purpose | When it is wrong |
|---|---|---|
| `.spectra-policy.yml` | Severity gate, minimum score, forbidden rules, required dimensions | The run fails ([SPEC-012](error-codes.md#spec-012)), also for a misspelt key |
| `.spectra-waivers.yml` | Signed exceptions | Broken YAML fails the run. A waiver that is incomplete, expired or not validly signed is ignored, so its finding stays |
| `.spectra-approvers.yml` | Public keys of people who may sign waivers | Broken YAML fails the run. An invalid entry is ignored |

A waiver names one `finding_signature`, a reason, the approver and an end date, 180
days ahead by default. It must be signed with the key of the approver it names.
`spectra waive` creates one.

A pull request can edit files in its own checkout. To judge it by trusted rules, set
`SPECTRA_POLICY_FILE` and `SPECTRA_APPROVERS_FILE` to copies outside the checkout.
The GitHub Action takes both from the base branch.
