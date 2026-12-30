"""Durable reservations. Never hold a database writer lock across tool runs."""

import os
import signal
import subprocess
import sys
import time
from uuid import uuid4

from . import evidence, policy
from .store import charge, lock, read

ACTIVE = ("queued", "running")


def candidate(state, key):
    if not isinstance(key, str) or key not in state["candidates"]:
        raise ValueError("unknown candidate")
    return state["candidates"][key]


def current_best(state, manifest, root):
    if key := state["best"]:
        current = candidate(state, key)
        evidence.validate(root, manifest, current)
        return current


def eligible(state, manifest, root, c, incumbent):
    if state["best"] != incumbent:
        raise ValueError("incumbent changed")
    if not policy.qualified(c, manifest):
        raise ValueError("unmet requirements or incomplete evidence")
    evidence.validate(root, manifest, c)
    best = current_best(state, manifest, root)
    if best and not policy.comparable(c, best, manifest):
        raise ValueError("incomparable electrical evidence")
    if best and policy.compare(c, best, manifest) >= 0:
        raise ValueError("no verified improvement over incumbent")
    if "refinement" in c and not policy.qualified(c, manifest, refined=True):
        raise ValueError("refined result failed or incomplete")
    if best and ("refinement" in c or "refinement" in best):
        if not all(policy.qualified(x, manifest, refined=True) for x in (best, c)):
            raise ValueError("both finalists require successful refined comparisons")
        if not policy.comparable(c, best, manifest, refined=True) or policy.compare(c, best, manifest, refined=True) >= 0:
            raise ValueError("improvement lost at finer timestep")


def schedule(store, manifest, key, *, stage=None, refine=False, baseline=False, confirm=False, incumbent=None):
    if stage is None:
        stage = "simulation" if manifest["electrical"] else "physical"
    if stage not in ("physical", "extraction", "simulation") or type(refine) is not bool:
        raise ValueError("invalid evaluation stage or refinement request")
    if stage != "physical" and not manifest["electrical"]:
        raise ValueError("electrical inputs were not pinned for this session")
    if refine and stage != "simulation":
        raise ValueError("refinement requires paired simulation")
    event = dict(op="reserve", candidate=key, stage=stage, confirm=confirm)
    with store.transaction(event) as state:
        c = candidate(state, key)
        if "locks" in manifest and (not baseline or key != manifest["locks"]["candidate"]):
            anchor = candidate(state, manifest["locks"]["candidate"])
            if anchor["physical"]["status"] != "pass":
                raise ValueError("unverified lock baseline")
            evidence.validate(store.root, manifest, anchor)
        if any(j["candidate"] == key and j["status"] in ACTIVE for j in state["jobs"].values()):
            raise ValueError("candidate already has an outstanding job")
        if not baseline and c["violations"]:
            raise ValueError("candidate violates frozen constraints")
        if confirm:
            eligible(state, manifest, store.root, c, incumbent)
            charge(manifest, state, "confirmations")
        else:
            field = "refinement" if refine else stage
            if not baseline and c.get(field, {}).get("status") in ("pass", "failed"):
                evidence.check_pins(manifest)
                evidence.validate(store.root, manifest, c)
                event["cached"] = True
                return dict(status=c[field]["status"], cached=True, candidate=key, stage=stage)
            if c["physical"]["status"] == "failed":
                raise ValueError("physical verification failed")
            charges = []
            if not baseline:
                if c["physical"]["status"] != "pass":
                    charges.append("physical")
                if stage != "physical":
                    charges.append("simulations")
            charge(manifest, state, *charges)
        job_id = event["job"] = uuid4().hex
        job = dict(job=job_id, status="queued", candidate=key, stage=stage, refine=refine, confirm=confirm,
                   baseline=baseline, incumbent=incumbent, created=time.time())
        state["jobs"][job_id] = job
        return job


def find(state, key):
    if not isinstance(key, str) or key not in state["jobs"]:
        raise ValueError("unknown job")
    return state["jobs"][key]


def cancel(store, key):
    with store.transaction(dict(op="cancel", job=key)) as state:
        job = find(state, key)
        if job["status"] not in ACTIVE:
            raise ValueError("job is already complete")
        job.update(status="cancelled", ended=time.time())
        return job


def _run(store, manifest, key, attempt, directory):
    command = [sys.executable, "-m", "anakim_layout.agents.worker", str(store.root), key, attempt]
    with (directory / "worker.log").open("w") as log:
        process = subprocess.Popen(command, start_new_session=True, stdout=log, stderr=subprocess.STDOUT)
        try:
            while process.poll() is None:
                if time.time() >= manifest["deadline"]:
                    return {"error": "wall time budget exhausted"}
                if find(store.state(), key)["status"] == "cancelled":
                    return {"error": "cancelled"}
                try:
                    process.wait(timeout=.3)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
    if process.returncode or not (directory / "outcome.json").exists():
        return {"error": f"worker exited with {process.returncode}, inspect worker.log"}
    return read(directory / "outcome.json")


def _complete(store, manifest, key, changes):
    event = dict(op="finish", job=key)
    with store.transaction(event) as state:
        job = find(state, key)
        if job["status"] == "cancelled":
            return job
        c = candidate(state, job["candidate"])
        job["ended"] = time.time()
        job["seconds"] = round(job["ended"] - job["started"], 4)
        if job["ended"] > manifest["deadline"]:
            changes = {"error": "wall time budget exhausted"}
        if "error" in changes:
            job.update(status="inconclusive", error=changes["error"])
        else:
            trial = c | changes
            result = changes.get("refinement" if job["refine"] else job["stage"], trial["physical"])
            job.update(status=result["status"], stage=result["stage"])
            if job["confirm"]:
                try:
                    if job["status"] == "pass":
                        eligible(state, manifest, store.root, c, job["incumbent"])
                        eligible(state, manifest, store.root, trial, job["incumbent"])
                        state["best"] = trial["id"]
                        c.update(changes)
                        c["confirmation"] = key
                        job["promoted"] = True
                except (RuntimeError, ValueError, OSError) as error:
                    job.update(status="inconclusive", error=str(error))
            else:
                c.update(changes)
                if job["baseline"]:
                    if c["physical"]["status"] == "pass" and state["fallback"] is None:
                        state["fallback"] = c["id"]
                    best = state["candidates"].get(state["best"])
                    if policy.qualified(c, manifest) and (not best or
                            policy.comparable(c, best, manifest) and policy.compare(c, best, manifest) < 0):
                        state["best"] = c["id"]
            event["metrics"] = policy.scores(trial, manifest)
        event.update(status=job["status"], candidate=c["id"], seconds=job["seconds"], best=state["best"])
        return job


def run(store, manifest, key):
    """A new worker can claim queued jobs or a running job whose owner died."""
    find(store.state(), key)
    directory = store.root / "jobs" / key
    try:
        with lock(directory / "owner.lock", wait=False):
            attempt = uuid4().hex
            out = directory / attempt
            with store.transaction(dict(op="run", job=key, attempt=attempt)) as state:
                job = find(state, key)
                if job["status"] not in ACTIVE:
                    return job
                if job["status"] == "running":
                    # The previous owner was interrupted. A retry needs a new reservation.
                    job.update(status="inconclusive", error="interrupted worker", ended=time.time())
                    return job
                job.update(status="running", started=time.time(), directory=str(out.relative_to(store.root)))
            out.mkdir()
            try:
                changes = _run(store, manifest, key, attempt, out)
            except (OSError, RuntimeError, ValueError) as error:
                changes = {"error": str(error)}
            return _complete(store, manifest, key, changes)
    except BlockingIOError:
        return find(store.state(), key)
