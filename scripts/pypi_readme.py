"""Make README links absolute, so they also work on the PyPI project page.

GitHub resolves ``docs/foo.md`` against the repository. PyPI does not, so the
same link is dead there and images don't load. The publish workflow runs this on
its own checkout just before the build. The README in the repository keeps its
relative links.

Usage: python scripts/pypi_readme.py README.md v1.2.3
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_REPO = "leocder07/spectra"
_IMAGE_SUFFIXES = (".svg", ".png", ".gif", ".jpg", ".jpeg", ".webp")
_FENCE = re.compile(r"(^```.*?^```$)", re.MULTILINE | re.DOTALL)
_MARKDOWN = re.compile(r"(\]\()([^)\s]+)(\))")
_HTML = re.compile(r"(\b(?:src|srcset|href)=\")([^\"]+)(\")")


def _absolute(target: str, ref: str) -> str:
    """Return ``target`` as a full GitHub URL, unless it already stands alone."""
    if re.match(r"[a-z][a-z0-9+.-]*:|#|//", target, re.IGNORECASE):
        return target
    if target.lower().endswith(_IMAGE_SUFFIXES):
        return f"https://raw.githubusercontent.com/{_REPO}/{ref}/{target}"
    return f"https://github.com/{_REPO}/blob/{ref}/{target}"


def absolutize(text: str, ref: str) -> str:
    """Rewrite relative Markdown and HTML links, leaving code blocks alone."""

    def _swap(match: re.Match[str]) -> str:
        return match[1] + _absolute(match[2], ref) + match[3]

    parts = _FENCE.split(text)
    for i in range(0, len(parts), 2):
        parts[i] = _HTML.sub(_swap, _MARKDOWN.sub(_swap, parts[i]))
    return "".join(parts)


def main() -> None:
    """Rewrite the given README in place for the given tag."""
    path, ref = Path(sys.argv[1]), sys.argv[2]
    path.write_text(absolutize(path.read_text(encoding="utf-8"), ref), encoding="utf-8")


if __name__ == "__main__":
    main()
