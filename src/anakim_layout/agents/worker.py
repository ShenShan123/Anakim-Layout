"""Run exactly one reserved check. No candidate code or paths come from JSON."""

from pathlib import Path
import sys
import traceback

from . import evidence
from .store import Store, read, write


def main():
    root, job_id, attempt = sys.argv[1:]
    store = Store(Path(root))
    state = store.state()
    job = state["jobs"][job_id]
    out = store.root / "jobs" / job_id / attempt
    try:
        candidate = state["candidates"][job["candidate"]]
        result = evidence.execute(store.root, read(store.manifest), candidate, job, out)
    except Exception as error:
        traceback.print_exc()
        result = {"error": str(error)}
    write(out / "outcome.json", result)


if __name__ == "__main__":
    main()
