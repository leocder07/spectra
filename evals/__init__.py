"""Offline eval harness for ``spectra analyze`` (maintainer tool, not shipped in the wheel).

Replays stored agent responses through the real pipeline and scores the
resulting reports against labelled repos. See ``golden_files/evals/README.md``.
"""

from evals.models import EvalError

__all__ = ["EvalError"]
