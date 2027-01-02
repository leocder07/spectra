# Sub-Processors

**Status:** Authoritative list — versioned in this repository.
**Version:** 0.3 (OpenAI, L.L.C. moves from planned to current, used only when the Customer selects it)
**Last reviewed:** 2027-01-01
**Owner:** Spectra Engineering (Vivek Kumar, Head of Engineering)

This document declares every Sub-Processor that Processes Customer Data on
Spectra's behalf, as required by the Data Processing Addendum
([`DPA.md`](./DPA.md), §5). It is the single source of truth for
Sub-Processor identity, purpose, region, retention, and the Customer's
ability to opt out.

Material changes to this list (additions, replacements, regional changes)
will be announced in [`CHANGELOG.md`](../../CHANGELOG.md) at least thirty
(30) days before they take effect.

---

## Current Sub-Processors

| Sub-processor       | Service     | Purpose                                            | Region                                                        | Retention                                                          | Customer can opt out                                  |
| ------------------- | ----------- | -------------------------------------------------- | ------------------------------------------------------------- | ------------------------------------------------------------------ | ----------------------------------------------------- |
| **Anthropic, PBC**  | Claude API  | LLM inference for the eight specialist agents (default provider) | United States (default); EU via Amazon Bedrock or Google Vertex AI (Q4 capability #14) | Per Anthropic's Commercial Terms — default 30 days, 0 days under ZDR | Yes — `--zdr` flag (Q2 capability #15, in flight)     |
| **OpenAI, L.L.C.**  | OpenAI API (Responses) | LLM inference for the eight agents, **only when the Customer selects `--provider openai`** | United States (default); regional options per OpenAI's data residency terms | Per OpenAI's API data controls — abuse-monitoring logs up to 30 days, excluded under OpenAI ZDR (approval-gated); not used for training by default; Spectra sends `store: false` | Yes — it is off unless selected; the default provider is Anthropic |

---

## Planned Sub-Processors

**These receive no Customer Data today.** No published release can send them
any. They are announced here at least thirty (30) days ahead, as
[`DPA.md`](./DPA.md) §5 requires. None takes effect earlier than 30 days
after the release whose [`CHANGELOG.md`](../../CHANGELOG.md) carries the notice.

| Sub-processor | Service | Purpose | Region | Retention | Customer can opt out |
| --- | --- | --- | --- | --- | --- |
| **Google LLC** | OSV.dev API | Matching dependency versions against published advisories, **only when the Customer passes `--check-deps`** | Not published by OSV.dev; assume United States | Not published by OSV.dev. A maintainer [stated](https://github.com/google/osv.dev/discussions/1131) that request bodies are not in its API logs. There is no data-processing agreement with Google for this service | Yes. It will be off unless selected |

---

## Notes

**Spectra has no other Sub-Processors.** No analytics provider, no error
reporter, no telemetry pipeline, no third-party logging service. Each scan
uses exactly one LLM provider, chosen by the Customer. The only outbound
network calls Spectra makes during a scan are:

1. To the Customer-specified Git host (`git clone --depth 1 --no-tags`),
   which is a Customer relationship and not a Spectra Sub-Processor.
2. To the selected LLM provider's API for inference, as declared above:
   Anthropic by default, or OpenAI when the Customer passes
   `--provider openai` (or sets `SPECTRA_PROVIDER=openai`). A scan on one
   provider sends nothing to the other.

No Customer Data is transmitted to PyPI, GitHub Actions infrastructure,
or any other third party as part of normal Service operation. Spectra
does not aggregate Customer code across customers, persist it on Spectra
infrastructure, or transmit it outside the single LLM API call per agent
invocation. The local SQLite cache lives on the Customer's machine
under `${XDG_CACHE_HOME:-~/.cache}/spectra/$UID/cache.db`; no Spectra
process ever reads from a Customer's cache.

---

## Region detail

Today, every inference request is routed to Anthropic's default endpoint
(US). Customers requiring EU residency should use the Q4 capability #14
flag set when it ships:

```bash
spectra analyze <repo> --region eu-west-1 --provider bedrock
```

Until that capability lands, EU-residency customers should not transmit
Personal Data of EEA Data Subjects through Spectra without first executing
appropriate Standard Contractual Clauses with Anthropic for the US transfer.

---

## Retention detail

Anthropic's default API retention applies a thirty (30) day abuse-detection
window to API request and response bodies. Anthropic's Zero Data Retention
configuration (ZDR) sets that window to zero days and is available to
qualifying Anthropic enterprise organisations on a per-organisation basis.

Spectra does not enforce ZDR on the Customer's behalf today. Q2 capability
#15 ships a `--zdr` flag that fails closed if the configured Anthropic API
key is not associated with a ZDR-enabled organisation; once shipped, this
gives the Customer a deterministic enforcement point rather than a
trust-but-verify posture.

---

## Change history

| Version | Release | Change | Notice |
|---|---|---|---|
| 0.3 | the first release with `--provider openai`, no earlier than 30 days after the release that carries the 0.2 notice | **OpenAI, L.L.C.** moves from planned to current, used only when the Customer selects `--provider openai`. The default provider and every existing data flow are unchanged. | Announced in version 0.2. |
| 0.2 | the release after v0.9.7 | Announced two planned Sub-Processors: **OpenAI, L.L.C.** and **Google LLC** (OSV.dev). Neither receives Customer Data yet. | `CHANGELOG.md`, under the release that carries it. |
| 0.1 | v0.5.0 | Initial declaration: Anthropic, PBC. | — |

---

## Change procedure

Adding, replacing, or materially changing a Sub-Processor requires:

1. A pull request updating this file.
2. A `CHANGELOG.md` entry under the upcoming release.
3. Thirty (30) days' notice between the release that adds the
   Sub-Processor and the date Customer Data first reaches it.

Customers who object to a new Sub-Processor may exercise the rights in
[`DPA.md`](./DPA.md) §5 within the notice window.

---

*Cross-references: [`DPA.md`](./DPA.md) · [`DATA_FLOW.md`](./DATA_FLOW.md)
· [`SECURITY.md`](../../SECURITY.md).*
