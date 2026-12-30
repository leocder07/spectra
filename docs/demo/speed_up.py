"""Speed up the waiting part of an asciinema v2 recording.

Only the timing changes: the printed text is checked to be identical.
Usage: python speed_up.py IN.cast OUT.cast START END FACTOR
"""

import json
import sys

FRAME_SECONDS = 0.125


def retime(t: float, start: float, end: float, factor: float) -> float:
    """Map an original timestamp to its sped-up one."""
    if t <= start:
        return t
    return start + (min(t, end) - start) / factor + max(t - end, 0)


def main(src: str, dst: str, start: float, end: float, factor: float) -> None:
    with open(src, encoding="utf-8") as f:
        header, *events = [json.loads(line) for line in f]
    printed = [(t, data) for t, kind, data in events if kind == "o"]
    out: list[tuple[float, str]] = []
    for t, data in printed:
        new = retime(t, start, end, factor)
        if out and start < t <= end and new - out[-1][0] < FRAME_SECONDS:
            out[-1] = (out[-1][0], out[-1][1] + data)
        else:
            out.append((new, data))
    if "".join(d for _, d in out) != "".join(d for _, d in printed):
        sys.exit("The printed text changed, so nothing was written")
    with open(dst, "w", encoding="utf-8") as f:
        f.write(json.dumps(header) + "\n")
        f.writelines(json.dumps([round(t, 3), "o", d]) + "\n" for t, d in out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], *map(float, sys.argv[3:6]))
