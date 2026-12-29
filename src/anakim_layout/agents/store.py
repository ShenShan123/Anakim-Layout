"""Durable job reservations and an append-only audit trail for one session."""

from collections import Counter
from contextlib import closing, contextmanager
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return sha256(encode(obj).encode()).hexdigest()


def file_hash(path):
    h = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(uuid4().hex + ".tmp")
    tmp.write_text(encode(value) + "\n")
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text())


@contextmanager
def lock(path, *, wait=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.db = self.root / "journal.sqlite3"
        self.manifest = self.root / "manifest.json"

    def initialize(self, manifest, candidates, baselines):
        self.root.mkdir(exist_ok=True, parents=True)
        with self.manifest.open("x") as stream:
            json.dump(manifest, stream, allow_nan=False, indent=2)
        state = dict(manifest=file_hash(self.manifest), candidates=candidates, baselines=baselines,
                     jobs={}, used=dict.fromkeys(manifest["budget"], 0), views={}, tried={},
                     best=None, fallback=None, media_seconds=0, media_bytes=0)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE session (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT)")
            db.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, timestamp REAL, event TEXT)")
            db.execute("INSERT INTO session VALUES(1,?)", (encode(state),))
            self._event(db, dict(op="start", baselines=baselines, manifest=state["manifest"]))

    @staticmethod
    def _event(db, event):
        db.execute("INSERT INTO events(timestamp,event) VALUES(?,?)", (time.time(), encode(event)))

    @contextmanager
    def transaction(self, event=None):
        if not self.db.is_file():
            raise ValueError("start a fresh session first")
        db = sqlite3.connect(self.db, timeout=30)
        try:
            with db:
                if event is not None:
                    db.execute("BEGIN IMMEDIATE")
                state = json.loads(db.execute("SELECT data FROM session").fetchone()[0])
                if state["manifest"] != file_hash(self.manifest):
                    raise RuntimeError("session manifest changed")
                yield state
                if event is not None:
                    db.execute("UPDATE session SET data=?", (encode(state),))
                    self._event(db, event)
        finally:
            db.close()

    def state(self):
        with self.transaction() as state:
            return state

    def append(self, event):
        with closing(sqlite3.connect(self.db, timeout=30)) as db, db:
            self._event(db, event)

    def history(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            return [dict(seq=i, time=t, **json.loads(data)) for i, t, data in
                    db.execute("SELECT seq,timestamp,event FROM events ORDER BY seq")]


def remaining(manifest, state):
    result = {k: v - state["used"][k] for k, v in manifest["budget"].items()}
    result["seconds"] = max(0, round(manifest["deadline"] - time.time(), 3))
    return result


def charge(manifest, state, *categories):
    available = remaining(manifest, state)
    if not available["seconds"]:
        raise TimeoutError("wall time budget exhausted")
    counts = Counter(categories)
    for key, count in counts.items():
        if available[key] < count:
            raise ValueError(f"{key} budget exhausted")
    for key, count in counts.items():
        state["used"][key] += count
