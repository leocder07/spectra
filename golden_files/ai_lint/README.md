# ai-lint corpus

Labelled cases for [`spectra ai-lint`](../../docs/ai-lint.md): for each rule,
risky setups it must report and safe twins it must not. Every case is written
for this corpus. None is copied from, or names, a real repository.

One YAML file per rule. Each entry is a small repository:

| Key | Meaning |
|---|---|
| `id` | Unique name |
| `why` | Why a careful reviewer would, or would not, report it |
| `expect` | Rule ids a reviewer would want reported. This is the ground truth, not what the tool does today |
| `known_gap` | Present only when the tool gets the case wrong today. Says why |
| `files` | Repository path to file content |

Files are embedded in YAML so no agent working in this repository loads them,
and hidden characters are written as escapes so a reviewer can see them.

```bash
python -m tests.ai_lint_corpus                 # per-rule results as a table
pytest tests/integration/test_ai_lint_corpus.py
```

The test fails when a case changes result, in either direction. If you fix a
`known_gap`, delete that key in the same change. To report a false positive,
add a case with the smallest workflow that shows it.
