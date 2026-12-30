"""Speed up the waiting part of an asciinema v2 recording.

Only the timing changes: the printed text is checked to be identical.
Usage: python speed_up.py IN.cast OUT.cast START END FACTOR
"""

import json
import sys
from typing import NamedTuple

FRAME_SECONDS = 0.125

Event = tuple[float, str]


class Wait(NamedTuple):
    """The part of the recording to speed up, in seconds, and by how much."""

    start: float
    end: float
    factor: float


def retime(t: float, wait: Wait) -> float:
    """Map an original timestamp to its sped-up one."""
    if t <= wait.start:
        return t
    waited = (min(t, wait.end) - wait.start) / wait.factor
    return wait.start + waited + max(t - wait.end, 0)


def speed_up(events: list[Event], wait: Wait) -> list[Event]:
    """Re-time events, joining those closer together than one frame."""
    out: list[Event] = []
    for t, data in events:
        new = retime(t, wait)
        waiting = wait.start < t <= wait.end
        if out and waiting and new - out[-1][0] < FRAME_SECONDS:
            out[-1] = (out[-1][0], out[-1][1] + data)
        else:
            out.append((new, data))
    return out


def main(src: str, dst: str, wait: Wait) -> None:
    """Write a sped-up copy of src to dst."""
    with open(src, encoding="utf-8") as f:
        header, *rows = [json.loads(line) for line in f]
    events = [(t, data) for t, kind, data in rows if kind == "o"]
    out = speed_up(events, wait)
    if "".join(d for _, d in out) != "".join(d for _, d in events):
        sys.exit("The printed text changed, so nothing was written")
    with open(dst, "w", encoding="utf-8") as f:
        f.write(json.dumps(header) + "\n")
        f.writelines(json.dumps([round(t, 3), "o", d]) + "\n" for t, d in out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], Wait(*map(float, sys.argv[3:6])))
