import argparse


def parse(argv: list[str]) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(prog="resize")
    parser.add_argument("image")
    parser.add_argument("--max-width", type=int, default=1200)
    return parser.parse_args(argv)
