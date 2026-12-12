"""Bound-session listener liveness: classify it, and let the bound session become the listener when it is missing.

The listener is the bound session's claiming `notes.py wait --events analysis --stage any`: the waiter that receives
every batch, review request and analysis round. It holds `.annotation-listener.<binding>.lock` for its whole life,
records its pid in that file while it holds it, and publishes a wait mark (bindingId, harness, sessionId, stage,
events, expiresAt). The lock proves that a listener process exists: the OS drops it when the process dies, even on
SIGKILL, and a reused pid cannot hold it. The holder's own mark tells a working listener from a suspended one. A
fresh mark with a live pid also counts, for a listener that could not take the lock. A pid file, a successful launch
or an online service never counts. Status probes take the lock shared, so they never conflict with each other and
only delay a caller that tries to take it: that caller tries again while no listener holds it exclusively.

Nothing here spawns a process. A listener started by the service could not wake the bound session and would
claim work into output nobody reads, so the bound session runs `notes.py ensure-wait` and becomes the listener
itself. Restoring never claims anything, never takes over a mismatched or absent binding, never preempts an
in-progress batch or round, and never restarts a stopped review.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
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
# How long one attempt at the listener lock waits: a status probe holds it shared for microseconds, and a listener
# on its way out lets go right after it drops its mark.
HOLD_SECONDS = 0.2
# How long the lock may stay busy with no listener holding it (a stalled status probe) before taking it fails.
RESERVE_SECONDS = 2.0
HOLDER_MAX_BYTES = 4096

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
    "lock-failed": 7,
}
RESTORABLE = ("missing", "exited", "stale")


def lock_path(review, binding_id):
    return Path(review) / f"{LOCK_PREFIX}{uuid.UUID(binding_id).hex}.lock"


def full_scope(mark):
    """Whether a wait receives everything the listener must: analysis rounds as well as batches, at every stage."""
    return mark.get("events") == "analysis" and mark.get("stage") == "any"


def _check_lock(path, fd):
    """Only the binding's own private file may be truncated, including on release."""
    try:
        info = fsutil.check_private_regular_file(path)
    except ValueError as error:
        raise OSError(errno.EPERM, "unsafe listener lock") from error
    opened = os.fstat(fd)
    if opened.st_nlink != 1 or not os.path.samestat(info, opened):
        raise OSError(errno.EPERM, "unsafe listener lock")


def _write_holder(path, fd, record):
    """Replace the holder record in the held lock file. Best effort: the lock alone proves that a listener exists."""
    with contextlib.suppress(OSError):
        _check_lock(path, fd)
        os.ftruncate(fd, 0)
        if record is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, (json.dumps(record) + "\n").encode("utf-8"))


def _acquire(stack, review, binding_id):
    """Take this binding's listener lock onto `stack` and record this process as its holder.

    Returns None once this process holds it, or the pid another listener recorded (0 when that is not known). Only
    a listener holds the lock exclusively. A lock that stays busy for RESERVE_SECONDS while no listener holds it (a
    stalled status probe) raises BlockingIOError, and any other failure to open or lock the file is raised too, so
    neither is ever taken for a live listener.
    """
    path = lock_path(review, binding_id)
    deadline = time.monotonic() + RESERVE_SECONDS
    while True:
        try:
            fd = stack.enter_context(
                fsutil.flocked(path, exclusive=True, nofollow=True, deadline=time.monotonic() + HOLD_SECONDS)
            )
        except BlockingIOError as error:
            holder = _holder(review, binding_id)
            if holder is not None:
                return holder
            if time.monotonic() >= deadline:
                raise BlockingIOError(
                    errno.EWOULDBLOCK, "listener lock stays busy with no listener holding it"
                ) from error
            continue
        _check_lock(path, fd)
        _write_holder(path, fd, {"version": 1, "pid": os.getpid(), "since": store.now_iso()})
        stack.callback(_write_holder, path, fd, None)
        return None


@contextlib.contextmanager
def hold(review, binding_id):
    """Hold this binding's listener lock for the with-block and record this process as its holder.

    Yields False when another listener holds it. The failures that `_acquire` raises are raised.
    """
    with contextlib.ExitStack() as stack:
        yield _acquire(stack, review, binding_id) is None


def _holder(review, binding_id):
    """None when no listener holds the lock; otherwise the pid its holder recorded, or 0 when that is not known.

    The probe takes the lock shared, so it conflicts only with a listener's exclusive hold, never with other probes.
    A lock file that is missing or cannot be opened is held by nobody; `hold` reports such a file as an error.
    """
    path = lock_path(review, binding_id)
    try:
        with fsutil.flocked(path, nonblocking=True, create=False, nofollow=True):
            return None
    except BlockingIOError:
        pass
    except OSError:
        return None
    try:
        record = json.loads(fsutil.read_private_bytes(path, max_bytes=HOLDER_MAX_BYTES))
    except (OSError, ValueError):
        return 0
    pid = record.get("pid") if isinstance(record, dict) else None
    return pid if isinstance(pid, int) and pid > 0 else 0


def _marks(review, binding):
    """Private, valid-named wait marks for this review, split by whether they belong to the bound identity."""
    found = []
    identity = wakeup.binding_identity(binding)
    for path in Path(review).glob(ledger.WAIT_PREFIX + "*.json"):
        try:
            mark = wakeup._read(path)  # a private regular file within the size limit and schema, like the binding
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


def listener_state(review, binding, *, scope="full", clean=False):
    """State of the bound identity's listener and the pids behind it.

    scope="full" counts only a wait that receives everything (`full_scope`): the listener that `ensure-wait` keeps.
    scope="any" counts every claiming wait of the bound identity: what the page shows as waiting, because a wait
    that takes only batches does receive them.

    alive: a fresh mark with a live pid, or the listener lock is held and its holder's own mark has not expired.
        Without pids, the holder has not published its mark yet (starting up) or has just dropped it (exiting).
    unresponsive: the listener lock is held but its holder's own mark has expired (e.g. a suspended process).
    stale: an expired mark whose pid is in use, but no listener holds the lock (e.g. a reused pid).
    exited: only marks of dead processes. missing: no mark at all.

    clean=True drops the marks that cannot belong to a working listener: those of dead processes and, while no
    listener holds the lock, the bound identity's expired ones (a suspended waiter rewrites its mark on resume).
    """
    holder = _holder(review, binding["bindingId"])
    fresh, expired, dead, holder_expired = [], [], False, False
    for path, pid, mark, mine in _marks(review, binding):
        try:
            alive = ledger.pid_alive(pid)
        except (OSError, OverflowError):
            alive = False
        counted = mine and (scope == "any" or full_scope(mark))
        if not alive:
            if clean:  # a dead process's mark proves nothing; drop only that file
                with contextlib.suppress(OSError):
                    path.unlink()
            dead = dead or counted
            continue
        if not counted:
            continue
        expires = mark.get("expiresAt")
        if isinstance(expires, (int, float)) and time.time() < expires:
            fresh.append(pid)
            continue
        expired.append(pid)
        if pid == holder and full_scope(mark):
            holder_expired = True
        elif clean and holder is None:
            with contextlib.suppress(OSError):
                path.unlink()
    if fresh:
        return "alive", fresh
    if holder is not None:
        return ("unresponsive", [holder]) if holder_expired else ("alive", [])
    if expired:
        return "stale", expired
    return ("exited" if dead else "missing"), []


def limited_waiters(review, binding):
    """Pids of the bound identity's live claiming waits with fresh marks that receive only some submissions.

    They are not the listener but still claim batches, so the agent is told about them: one left behind by an old
    host process would claim work into output that never reaches the session.
    """
    pids = []
    for _path, pid, mark, mine in _marks(review, binding):
        expires = mark.get("expiresAt")
        if not mine or full_scope(mark) or not isinstance(expires, (int, float)) or time.time() >= expires:
            continue
        try:
            if ledger.pid_alive(pid):
                pids.append(pid)
        except (OSError, OverflowError):
            continue
    return pids


def inspect(review, harness=None, session=None, *, clean=False, check_caller=True):
    """Classify the review. `state` is either a final reason or one of RESTORABLE.

    Checks run in one order for every caller: stopped, binding, event adapter, caller identity, then the
    listener and the batch queue. `batch` is none, pending (a batch or analysis round waits to be received)
    or in-progress; an in-progress item is never preempted. check_caller=False skips the identity check, for
    read-only reports that classify the bound session's own listener.
    """
    review = Path(review).resolve()
    result: dict[str, Any] = {"state": "unbound", "listener": "missing", "batch": "none", "pids": [], "limited": []}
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
    result.update(listener=listener, pids=pids, limited=limited_waiters(review, binding))
    try:
        if analysis_store.agent_busy(review):
            result["batch"] = "in-progress"
        elif analysis_store.queue(review) or any(
            i.get("status") in store.CLAIM_STATUSES["any"]
            for i in store.receiver_batches(review, store.handoff_load(review)["items"])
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


def _dispatch(review):
    return wakeup.dispatch_lock(review, deadline=time.monotonic() + 5)


@contextlib.contextmanager
def ensure(review, harness=None, session=None):
    """Classify the review and, when the bound listener is missing, stale or exited, reserve the listener slot.

    Yields the inspection. State "restoring" means this process now holds the binding's listener lock and must
    become the listener (run the claiming `wait`) inside the with-block; the lock is released when it ends.
    The listener lock alone keeps two concurrent callers from both becoming listeners. An alive verdict without
    pids (the holder starting up or on its way out) is settled by trying the lock, which a leaving listener lets
    go of within HOLD_SECONDS. "alive" after a try names the holder that was seen, with no pid only when it
    recorded none. A lock that cannot be opened or locked, or that stays busy with no listener holding it,
    yields "lock-failed".
    """
    review = Path(review).resolve()
    with contextlib.ExitStack() as listener_lock:
        with contextlib.ExitStack() as dispatch:
            try:
                dispatch.enter_context(_dispatch(review))
            except OSError as error:
                yield {"state": "lock-failed", "reason": str(error), "limited": []}
                return
            result = inspect(review, harness, session, clean=True)
            unconfirmed = result["state"] == "alive" and not result["pids"]
            if result["state"] in RESTORABLE or unconfirmed:
                try:
                    holder = _acquire(listener_lock, review, result["bindingId"])
                except OSError as error:
                    result = {**result, "state": "lock-failed", "reason": str(error)}
                else:
                    if holder is None:
                        if unconfirmed:  # the holder was on its way out and let go
                            result = {**result, "listener": "exited"}
                        result = {**result, "state": "restoring"}
                    else:  # another listener holds the lock; report the pid it recorded
                        result = {**result, "state": "alive", "listener": "alive", "pids": [holder] if holder else []}
        yield result


@contextlib.contextmanager
def reserve(review, binding):
    """For a full-scope claiming wait started directly: hold the listener lock unless another listener has it.

    Runs under the same dispatch lock as `ensure` and first drops the marks that cannot belong to a working
    listener, so a probe never pairs this holder with a stale mark. Yields whether this process holds the lock;
    a lock that cannot be opened or locked, or that stays busy with no listener holding it, is raised.
    """
    with contextlib.ExitStack() as listener_lock:
        with _dispatch(review):
            listener_state(review, binding, clean=True)
            held = listener_lock.enter_context(hold(review, binding["bindingId"]))
        yield held
