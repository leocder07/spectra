"""``python -m evals``: replay recording sets. Never calls a model."""

from __future__ import annotations

import argparse
import sys

from pydantic import ValidationError

from evals.models import EvalError
from evals.report import render, render_comparison
from evals.runner import evaluate
from evals.store import Store, write_result


def main(argv: list[str] | None = None) -> int:
    """Run the command. Returns 0 on success, 1 on a baseline mismatch, 2 on error."""
    args = _parser().parse_args(argv)
    commands = {"run": _run, "check": _check, "compare": _compare}
    try:
        return commands[args.command](Store(), args)
    except (EvalError, OSError, ValidationError) as exc:
        sys.stderr.write(f"✗ {exc}\n")
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="replay one set and print its result")
    run.add_argument("set", nargs="?", default="synthetic")
    run.add_argument("--json", action="store_true", help="print the full result as JSON")
    check = sub.add_parser("check", help="fail when a set's result differs from its baseline")
    check.add_argument("set", nargs="?", default="synthetic")
    check.add_argument("--update", action="store_true", help="write the current result as the baseline")
    compare = sub.add_parser("compare", help="show two sets side by side")
    compare.add_argument("before")
    compare.add_argument("after")
    return parser


def _run(store: Store, args: argparse.Namespace) -> int:
    result = evaluate(store, args.set)
    _print(result.model_dump_json(indent=2) if args.json else render(result))
    return 0


def _check(store: Store, args: argparse.Namespace) -> int:
    path = store.baseline_path(args.set)
    current = evaluate(store, args.set).model_dump_json(indent=2) + "\n"
    if args.update:
        write_result(path, current)
        _print(f"✓ wrote {path}")
        return 0
    if not path.is_file():
        raise EvalError(f"no baseline at {path}; create it with --update")
    if path.read_text("utf-8") == current:
        _print(f"✓ {args.set} matches its baseline")
        return 0
    _print(f"✗ {args.set} differs from its baseline\n  Review it with 'run', then accept it with 'check --update'")
    return 1


def _compare(store: Store, args: argparse.Namespace) -> int:
    _print(render_comparison(evaluate(store, args.before), evaluate(store, args.after)))
    return 0


def _print(text: str) -> None:
    sys.stdout.write(f"{text}\n")


if __name__ == "__main__":
    sys.exit(main())
