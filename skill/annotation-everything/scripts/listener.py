"""Bound-session listener liveness: classify it, and let the bound session become the listener when it is missing.

A bound claiming `notes.py wait` holds `.annotation-listener.<binding>.lock` for its whole life and publishes a
wait mark (bindingId, harness, sessionId, expiresAt). The lock proves that a listener process exists: the OS
drops it when the process dies, even on SIGKILL, and a reused pid cannot hold it. A fresh mark with a live pid
also counts, for a waiter that could not take the lock. A pid file, a successful launch or an online service
never counts.

Nothing here spawns a process. A listener started by the service could not wake the bound session and would
claim work into output nobody reads, so the bound session runs `notes.py ensure-wait` and becomes the listener
itself. Restoring never claims anything, never takes over a mismatched or absent binding, never preempts an
in-progress batch or round, and never restarts a stopped review.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
import sys
import time
from typing import Any
import uuid

import analysis_store
import fsutil
import ledger
import notes_store as store
import review_stop
import wakeup

LOCK_PREFIX = ".annotation-listener."
SCRIPT = Path(__file__).resolve().with_name("notes.py")
HOLD_SECONDS = 0.2  # a status probe holds the lock for microseconds; a real listener holds it for its life

# state -> exit code of `notes.py ensure-wait` when it does not become the listener. 0 and 3 stay `wait`'s own
# (work received, timed out), so a background task that returns at once never looks like a wakeup with work;
# 2 and 4 keep `wait`'s meaning (binding refused, review stopped).
EXIT_CODES = {
    "alive": 10,
    "event-adapter": 11,
    "binding-mismatch": 2,
    "unbound": 2,
    "binding-invalid": 2,
    "stopped": 4,
    "in-progress": 5,
    "unresponsive": 6,
}
RESTORABLE = ("missing", "exited", "stale")


def lock_path(review, binding_id):
    return Path(review) / f"{LOCK_PREFIX}{uuid.UUID(binding_id).hex}.lock"


@contextlib.contextmanager
def hold(review, binding_id):
    """Hold this binding's listener lock for the with-block; yields False when another listener holds it."""
    stack = contextlib.ExitStack()
    try:
        path = lock_path(review, binding_id)
        stack.enter_context(fsutil.flocked(path, exclusive=True, deadline=time.monotonic() + HOLD_SECONDS))
        held = True
    except (OSError, ValueError):
        held = False
    with stack:
        yield held


def _lock_held(review, binding_id):
    try:
        with fsutil.flocked(lock_path(review, binding_id), exclusive=True, nonblocking=True, create=False):
            return False
    except BlockingIOError:
        return True
    except (OSError, ValueError):
        return False


def _marks(review, binding):
    """Valid-named wait marks for this review, split by whether they belong to the bound identity."""
    found = []
    identity = wakeup.binding_identity(binding)
    for path in Path(review).glob(ledger.WAIT_PREFIX + "*.json"):
        try:
            mark = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(mark, dict):
                continue
            pid = mark.get("pid")
            if not isinstance(pid, int) or pid <= 0 or path.name != ledger.wait_file(review, pid).name:
                continue
            mine = (
                mark.get("bindingId") == binding["bindingId"]
                and {k: mark.get(k) for k in ("harness", "sessionId")} == identity
            )
            found.append((path, pid, mark, mine))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return found


def listener_state(review, binding, *, clean=False):
    """State of the bound identity's `notes.py wait` and the pids behind it.

    alive: a fresh mark with a live pid, or the listener lock is held and no expired mark is left (starting up).
    unresponsive: the listener lock is held but the mark has expired (e.g. a suspended process); not restorable.
    stale: an expired mark whose pid is in use, but no listener holds the lock (e.g. a reused pid).
    exited: only marks of dead processes. missing: no mark at all.
    """
    held = _lock_held(review, binding["bindingId"])
    fresh, expired, dead = [], [], False
    for path, pid, mark, mine in _marks(review, binding):
        try:
            alive = ledger.pid_alive(pid)
        except (OSError, OverflowError):
            alive = False
        if not alive:
            if clean:  # a dead process's mark proves nothing; drop only that file
                with contextlib.suppress(OSError):
                    path.unlink()
            dead = dead or mine
            continue
        if not mine:
            continue
        expires = mark.get("expiresAt")
        (fresh if isinstance(expires, (int, float)) and time.time() < expires else expired).append(pid)
    if fresh:
        return "alive", fresh
    if held:
        return ("unresponsive", expired) if expired else ("alive", [])
    if expired:
        return "stale", expired
    return ("exited" if dead else "missing"), []


def inspect(review, harness=None, session=None, *, clean=False, check_caller=True):
    """Classify the review. `state` is either a final reason or one of RESTORABLE.

    Checks run in one order for every caller: stopped, binding, event adapter, caller identity, then the
    listener and the batch queue. `batch` is none, pending (a batch or analysis round waits to be received)
    or in-progress; an in-progress item is never preempted. check_caller=False skips the identity check, for
    read-only reports that classify the bound session's own listener.
    """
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
    if check_caller:
        try:
            if wakeup.caller_identity(harness, session) != wakeup.binding_identity(binding):
                return {**result, "state": "binding-mismatch"}
        except ValueError:
            return {**result, "state": "binding-mismatch"}
    listener, pids = listener_state(review, binding, clean=clean)
    result.update(listener=listener, pids=pids)
    try:
        if analysis_store.agent_busy(review):
            result["batch"] = "in-progress"
        elif analysis_store.queue(review) or any(
            i.get("status") in store.CLAIM_STATUSES["any"] for i in store.handoff_load(review)["items"]
        ):
            result["batch"] = "pending"
    except (OSError, ValueError, KeyError):
        pass
    if result["batch"] == "in-progress":
        return {**result, "state": "in-progress"}
    return {**result, "state": listener}


def public_status(review):
    """Read-only state for status output: the same classification as `inspect`, without the caller check,
    cleanup, paths, pids or error text."""
    try:
        result = inspect(review, check_caller=False)
    except (OSError, ValueError, KeyError):
        return {"state": "binding-invalid"}
    if "bindingId" not in result or result["state"] == "event-adapter":
        return {"state": result["state"]}
    return {k: result[k] for k in ("state", "listener", "batch")}


def ensure_command(review, binding):
    """The command the bound session runs to become the listener, with the binding's own identity."""
    identity = wakeup.binding_identity(binding)
    return [
        sys.executable,
        str(SCRIPT),
        "ensure-wait",
        str(Path(review).resolve()),
        "--harness",
        identity["harness"],
        "--session",
        identity["sessionId"],
    ]


@contextlib.contextmanager
def ensure(review, harness=None, session=None):
    """Classify the review and, when the bound listener is missing, stale or exited, reserve the listener slot.

    Yields the inspection. State "restoring" means this process now holds the binding's listener lock and must
    become the listener (run the claiming `wait`) inside the with-block; the lock is released when it ends.
    The dispatch lock keeps a bind or unbind from slipping between inspection and reservation; the listener lock
    alone keeps two concurrent callers from both becoming listeners.
    """
    review = Path(review).resolve()
    with contextlib.ExitStack() as listener_lock:
        with contextlib.ExitStack() as dispatch:
            with contextlib.suppress(OSError):
                dispatch.enter_context(wakeup.dispatch_lock(review, deadline=time.monotonic() + 5))
            result = inspect(review, harness, session, clean=True)
            if result["state"] in RESTORABLE:
                if listener_lock.enter_context(hold(review, result["bindingId"])):
                    result = {**result, "state": "restoring"}
                else:  # another caller just became the listener and has not published its mark yet
                    result = {**result, "state": "alive", "listener": "alive"}
        yield result
