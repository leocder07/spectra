# Demo recording

`spectra-demo.gif` in the project README is a real run, recorded on
30 December 2026 with the released `spectra-ai` 0.9.5:

```bash
spectra analyze https://github.com/sindresorhus/p-limit --quick --no-cache \
  --no-memory --max-cost-usd 3 --audit-sink file:audit.jsonl
```

It took 294 seconds and cost $1.42. With `--max-cost-usd`, Spectra runs the
six specialists one after another so it can check the spend between them.
Without a cap they run in parallel.

- `spectra-demo.cast.gz` is the original recording, unedited, at full length.
- `speed_up.py` speeds up the wait for the specialists 30 times. It changes
  only the timing, and stops if the printed text would differ.

## Rebuild the GIF

Needs [agg](https://github.com/asciinema/agg) 1.5.0 or later.

```bash
gunzip -k docs/demo/spectra-demo.cast.gz
python docs/demo/speed_up.py docs/demo/spectra-demo.cast /tmp/fast.cast 11.5 297 30
agg /tmp/fast.cast docs/demo/spectra-demo.gif --speed 1.3 --idle-time-limit 2 \
  --last-frame-duration 6 --theme monokai --font-size 16
```

`11.5` and `297` are the seconds where the wait starts and ends. They will
differ in another recording.

## Record a new one

Uses [asciinema](https://asciinema.org) 2. Set `ANTHROPIC_API_KEY` first; the
run is billed to it.

```bash
pip install spectra-ai "asciinema<3"
asciinema rec docs/demo/spectra-demo.cast --cols 100 --rows 32 \
  --command "spectra analyze https://github.com/sindresorhus/p-limit --quick --audit-sink file:audit.jsonl"
```

Before committing:

- Don't stage, edit or fake the numbers. What's on screen must be what
  Spectra printed.
- Check nothing private is on screen: no API key and no local paths.
  `--audit-sink` keeps the audit log, which names your git account, out of
  the terminal.
- Keep the GIF under about 3 MB, and say "sped up" in the caption.
- Update the time, cost and version in the README caption and on this page.
