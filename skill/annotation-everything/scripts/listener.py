"""Bound-session listener liveness: classify it and restore `notes.py wait` when it is missing.

Evidence of life is a fresh wait mark (bindingId, harness, sessionId match, expiresAt not passed) whose
pid is alive. A pid file or a successful spawn alone never counts. Restoring never claims anything,
never takes over a mismatched or absent binding, and never restarts a stopped review.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import analysis_store
import ledger
import notes_store as store
import review_stop
import wakeup

LOG_FILE = ".annotation-listener.log"
SCRIPT = Path(__file__).resolve().with_name("notes.py")

# state -> exit code of `notes.py ensure-wait`
EXIT_CODES = {
    "alive": 0,
    "restored": 0,
    "event-adapter": 0,
    "binding-mismatch": 2,
    "unbound": 2,
    "binding-invalid": 2,
    "stopped": 4,
    "in-progress": 5,
    "backlog-pending": 7,
    "launch-unverified": 6,
    "unsupported": 6,
}
RESTORABLE = ("missing", "exited", "stale")


def _marks(review, binding):
    """Valid-named wait marks for this review, split by whether they belong to the bound identity."""
    found = []
    for path in Path(review).glob(ledger.WAIT_PREFIX + "*.json"):
        try:
            mark = json.loads(path.read_text(encoding="utf-8"))
            pid = mark.get("pid")
            if not isinstance(mark, dict) or not isinstance(pid, int) or pid <= 0:
                continue
            if path.name != ledger.wait_file(review, pid).name:
                continue
            mine = mark.get("bindingId") == binding["bindingId"] and {
                k: mark.get(k) for k in ("harness", "sessionId")
            } == wakeup.binding_identity(binding)
            found.append((path, pid, mark, mine))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return found


def listener_state(review, binding, *, clean=False):
    """alive / stale / exited / missing for the bound identity's `notes.py wait`."""
    state, pids = "missing", []
    rank = {"missing": 0, "exited": 1, "stale": 2, "alive": 3}
    for path, pid, mark, mine in _marks(review, binding):
        alive = ledger.pid_alive(pid)
        if not alive and clean:  # a dead process's mark proves nothing; drop only that file
            with contextlib.suppress(OSError):
                path.unlink()
        if not mine:
            continue
        expires = mark.get("expiresAt")
        fresh = isinstance(expires, (int, float)) and time.time() < expires
        this = "exited" if not alive else "alive" if fresh else "stale"
        if this == "alive":
            pids.append(pid)
        if rank[this] > rank[state]:
            state = this
    return state, pids


def inspect(review, harness=None, session=None, *, clean=False):
    """Classify the review. `state` is either a terminal reason or one of RESTORABLE."""
    review = Path(review).resolve()
    result: dict[str, Any] = {"state": "unbound", "listener": "missing", "batch": "none", "pids": []}
    try:
        manifest = ledger.read_manifest(review)
        if not review_stop.accepts_work(review, manifest=manifest):
            return {**result, "state": "stopped"}
        binding = wakeup.load_binding(review, manifest=manifest)
    except (OSError, ValueError, KeyError) as error:
        return {**result, "state": "binding-invalid", "reason": str(error)}
    if not binding:
        return result
    result.update(bindingId=binding["bindingId"], adapter=binding["adapter"], **wakeup.binding_identity(binding))
    if binding["adapter"] == "codex-desktop":
        return {**result, "state": "event-adapter"}
    try:
        if wakeup.caller_identity(harness, session) != wakeup.binding_identity(binding):
            return {**result, "state": "binding-mismatch"}
    except ValueError:
        return {**result, "state": "binding-mismatch"}
    listener, pids = listener_state(review, binding, clean=clean)
    result.update(listener=listener, pids=pids)
    try:
        items = store.handoff_load(review)["items"]
        if wakeup._batch_in_progress(review) or analysis_store.has_claimed_round(review):
            result["batch"] = "in-progress"
        elif any(i.get("status") in store.CLAIM_STATUSES["any"] for i in items):
            result["batch"] = "pending"
    except (OSError, ValueError, KeyError):
        pass
    if result["batch"] == "in-progress":
        return {**result, "state": "in-progress"}
    return {**result, "state": "alive" if listener == "alive" else listener}


def public_status(review):
    """Read-only listener state for status output; no caller check, no cleanup, no paths."""
    try:
        review = Path(review).resolve()
        binding = wakeup.load_binding(review)
        if not binding:
            return {"state": "unbound"}
        if binding["adapter"] == "codex-desktop":
            return {"state": "event-adapter"}
        if not review_stop.accepts_work(review):
            return {"state": "stopped"}
        return {"state": listener_state(review, binding)[0]}
    except (OSError, ValueError, KeyError):
        return {"state": "binding-invalid"}


def wait_argv(review, identity):
    return [
        sys.executable,
        str(SCRIPT),
        "wait",
        str(Path(review).resolve()),
        "--events",
        "analysis",
        "--harness",
        identity["harness"],
        "--session",
        identity["sessionId"],
    ]


def _spawn(review, identity):
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True
    fd = os.open(str(Path(review) / LOG_FILE), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        return subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            wait_argv(review, identity),
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            close_fds=True,
            **kwargs,
        )
    finally:
        os.close(fd)


def ensure(review, harness=None, session=None, *, spawn=True, timeout=5.0):
    """Make sure the bound session has a live listener.

    A pending backlog is never swallowed by a detached process: it is reported as backlog-pending so the
    bound session runs `notes.py ensure-wait` in the foreground and receives the batch itself.
    spawn=False only inspects (cleaning dead marks) and returns a restorable state for the caller to
    become the listener in the foreground, which is what a background-notification host needs.
    """
    review = Path(review).resolve()
    try:
        lock = wakeup.dispatch_lock(review, deadline=time.monotonic() + 5)
        lock.__enter__()
    except (OSError, BlockingIOError):
        return {**inspect(review, harness, session), "note": "ensure-busy"}
    try:
        result = inspect(review, harness, session, clean=True)
        if result["state"] not in RESTORABLE or not spawn:
            return result
        if result["batch"] == "pending":
            # A detached listener would claim the backlog into a private log nobody reads.
            return {**result, "state": "backlog-pending"}
        identity = wakeup.binding_identity(wakeup.load_binding(review))
        try:
            proc = _spawn(review, identity)
        except (OSError, ValueError) as error:
            return {**result, "state": "unsupported", "reason": str(error)}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            listener, pids = listener_state(review, wakeup.load_binding(review))
            if listener == "alive" and proc.pid in pids:
                return {**result, "state": "restored", "listener": "alive", "pids": pids}
            if proc.poll() is not None:
                # exited right away: e.g. it returned a claimed batch or was refused; not a live listener
                break
            time.sleep(0.05)
        return {**result, "state": "launch-unverified", "spawnedPid": proc.pid}
    finally:
        lock.__exit__(None, None, None)
