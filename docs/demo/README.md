# Demo GIF: recording plan

The README has a slot for a short terminal recording. It stays empty until
someone records a real run. Don't stage, edit or fake the numbers in a
recording: what's on screen must be what Spectra printed.

## What the GIF should show (about 20 to 30 seconds after speed-up)

1. The command: `spectra analyze https://github.com/sindresorhus/p-limit --quick`
   (small repo, so the run is short and cheap).
2. The stage lines: ingest, pre-flight secret scan, plan, the six
   specialists finishing, merge, report.
3. The final scorecard with the grade, findings count, time and cost.
4. Optional second scene: the PR comment Spectra posts on a pull request
   (a screenshot from the dogfood workflow in this repo works).

## How to record it

Uses [asciinema](https://asciinema.org) to capture the real run and
[agg](https://github.com/asciinema/agg) to turn it into a GIF. Waiting time
is compressed, which is fine as long as the caption says "sped up".

```bash
pip install spectra-ai asciinema
cargo install --git https://github.com/asciinema/agg   # or download a release binary

export ANTHROPIC_API_KEY=sk-ant-...
asciinema rec docs/demo/spectra-demo.cast \
  --cols 100 --rows 32 \
  --command "spectra analyze https://github.com/sindresorhus/p-limit --quick -o /tmp/demo.html"

agg docs/demo/spectra-demo.cast docs/demo/spectra-demo.gif \
  --idle-time-limit 1 --speed 1.5 --theme monokai --font-size 16
```

Cost: one quick scan of a small repo, typically well under the full-scan
range in the [leaderboard](../launch/leaderboard.md).

## Before committing

- Keep the GIF under about 3 MB so the README loads fast (lower
  `--font-size` or `--cols` if needed).
- Check nothing private is on screen: no API key, no local paths you
  don't want public.
- In the README, uncomment the image line in the "Demo" section and add
  "(sped up)" to the alt text.
- Commit both `spectra-demo.cast` (the source) and `spectra-demo.gif`.
