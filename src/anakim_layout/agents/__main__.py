"""Process a single JSON request or stream one request per line."""

import argparse
import json
from pathlib import Path
import sys

from . import Session


def _invalid_number(token):
    raise ValueError(f"invalid JSON number {token}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, type=Path)
    parser.add_argument("--request", help="one JSON object, defaults to a JSON Lines stream on stdin")
    args = parser.parse_args()
    session = Session(args.session)
    for line in [args.request] if args.request else sys.stdin:
        try:
            result = session.request(json.loads(line, parse_constant=_invalid_number))
        except ValueError as error:
            result = dict(version=1, status="rejected", stage="json", error=str(error))
        print(json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
