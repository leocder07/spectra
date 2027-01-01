# Rule names

Each finding from a specialist agent carries a rule name in `rule_id`, chosen from
the list below. JSON and HTML reports show it. The model picks the name, so it can
pick a wrong one, or none. Treat a rule match as helpful, not guaranteed. A severity
gate does not depend on these names.

Block a rule in `.spectra-policy.yml`:

```yaml
forbidden_rule_ids:
  - hardcoded-secret
```

Ignore one finding with a comment on the line above it (`#` or `//`):

```python
# spectra: ignore-next-line hardcoded-secret
EXAMPLE_KEY = "not-a-real-key"
```

A comment cannot hide a rule that the policy forbids, or a prompt-injection finding.
Those need a signed waiver: `spectra waive --rule-id hardcoded-secret ...`.

## Architecture

- `circular-dependency`
- `layer-violation`
- `god-class`
- `tight-coupling`
- `missing-abstraction`
- `global-state`
- `inconsistent-structure`

## Security

- `hardcoded-secret`
- `sql-injection`
- `command-injection`
- `code-injection`
- `cross-site-scripting`
- `path-traversal`
- `server-side-request-forgery`
- `unsafe-deserialization`
- `missing-authentication`
- `broken-access-control`
- `missing-input-validation`
- `weak-cryptography`
- `insecure-transport`
- `sensitive-data-exposure`
- `insecure-configuration`
- `missing-rate-limit`

## Quality

- `high-complexity`
- `long-function`
- `duplicate-code`
- `dead-code`
- `poor-naming`
- `missing-tests`
- `poor-error-handling`
- `weak-typing`
- `logic-error`

## Documentation

- `missing-readme-section`
- `missing-api-docs`
- `missing-docstring`
- `outdated-docs`
- `missing-examples`
- `missing-changelog`
- `missing-decision-record`

## Maintainability

- `vulnerable-dependency`
- `outdated-dependency`
- `unmaintained-dependency`
- `unpinned-dependency`
- `missing-lockfile`
- `unused-dependency`
- `license-conflict`
- `missing-update-automation`

## Performance

- `n-plus-one-query`
- `unbounded-growth`
- `memory-leak`
- `missing-cache`
- `blocking-io`
- `inefficient-algorithm`
- `missing-pagination`
- `missing-timeout`
- `sequential-io`

Rules from `spectra ai-lint` are listed in [ai-lint.md](ai-lint.md). They work in
`forbidden_rule_ids` too.
