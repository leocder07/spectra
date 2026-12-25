# Grading evals

`python -m evals` replays stored agent responses through Spectra's real agents
and pipeline, then checks the reports against repos whose defects are known. It
never calls a model and needs no API key.

**The only set today, `synthetic`, was written by hand.** Its numbers check the
harness and Spectra's own code: parsing, the 0.7 confidence cut, merging,
critique handling and scoring. They are not a measurement of any model, so don't
quote them as one.

## Commands

```bash
python -m evals run [SET] [--json]     # replay a set (default: synthetic)
python -m evals check [SET]            # exit 1 if the result differs from its baseline
python -m evals check [SET] --update   # accept the current result as the baseline
python -m evals compare BEFORE AFTER   # two sets side by side
```

The test suite also compares `synthetic` with its baseline, so a change to
scoring shows up in the pull request as a baseline diff.

## Cases

Each case holds one defect. `flawed/` contains it and `fixed/` is the same repo
without it. `case.json` labels the defect: file, lines, accepted dimensions and
severities, and keywords. Labels stay outside both repos, so the agents never
see them.

A finding counts as the labelled defect when the file, dimension and at least
one keyword match and its lines come within 3 lines of the label. In the fixed
repo the line check is dropped: reporting the defect there at all is wrong.

## What is counted

| Line | Meaning |
|---|---|
| defects found by specialists | A specialist reported it with confidence of at least 0.7 |
| defects in the final report | It also survived merging and critique. `lost` cases did not |
| severity acceptable | Of those, how many have a severity the label accepts |
| false alarms on fixed code | The defect was reported although it is gone |
| fixed code scores higher | The labelled dimension scores higher after the fix |
| findings without a label | Not counted as wrong. They may be real, so read them |
| agent failures | Agents with no usable output |

Results are counts because six cases are too few for percentages.

## Known result: a clean dimension scores 70

In the baseline, fixing the only defect lowers the score in two cases
(`sql-injection` 85.5 to 70.0, `layer-violation` 97.2 to 70.0). A dimension with
no findings gets `DEFAULT_DIMENSION_SCORE`, which is 70, while one low finding
costs at most 1 point from 100. The baseline records this behaviour. It does not
endorse it.

## Stored responses

`recordings/<set>/set.json` gives the set's kind. Each
`recordings/<set>/<case>/<variant>.json` holds one response per agent.

- `synthetic`: hand-written, with no provenance.
- `recorded`: from a model. Each response also stores the model, the effort and
  a hash of the prompt it answered. If the prompt has changed, the replay stops
  with an error, because the old answer says nothing about the new prompt.
  CritiqueAgent's prompt contains the specialists' findings, so a change to
  parsing or merging can make its recordings stale too.

`evals.runner.capture_responses` runs the pipeline against a gateway you pass in
and returns responses in the `recorded` format. No command calls it with a live
gateway, because recording costs money and needs the maintainer's approval.

To compare two models, record one set for each and run `compare`. It refuses to
compare a synthetic set with a recorded one. Model output varies between runs,
so one recording per model can't separate a small difference from noise.

## Not covered

File selection, preflight, the cache and report rendering are not exercised:
every file in a case is passed to the agents directly.
