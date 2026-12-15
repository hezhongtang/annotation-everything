"""Persistent, review-scoped stop coordination."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
import time
import uuid

import fsutil
import ledger
import notes_store as store
import review_save
import wakeup

STATE_FILE = ".annotation-stop.json"
LOCK_FILE = ".annotation-stop.lock"
OPERATION_LOCK = ".annotation-stop-operation.lock"
SCHEMA = 1
COMPONENTS = ("gate", "save", "waiters", "hooks", "agent", "http")
STOP_INTERRUPTED = "stop-interrupted"
# Storages the reviewer accepted as never confirming are remembered across restarts, most recent last.
ACCEPTANCE_HISTORY = 20


class OperationBusy(Exception):
    """Another process is coordinating this review's start or stop."""


@contextlib.contextmanager
def operation(review, *, deadline=None, create=True):
    # Keep the state lock short so queries and hook registration can proceed during a stop.
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(
                fsutil.flocked(
                    Path(review) / OPERATION_LOCK, exclusive=True, nofollow=True, deadline=deadline, create=create
                )
            )
        except BlockingIOError:
            raise OperationBusy from None
        yield


@contextlib.contextmanager
def stop_attempt(review, *, deadline):
    """An overlapping stop waits for the current result without starting another attempt."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(operation(review, deadline=time.monotonic()))
        except OperationBusy:
            with contextlib.suppress(OperationBusy):
                stack.enter_context(operation(review, deadline=deadline))
            yield False
        else:
            yield True


def remaining(deadline):
    return max(0.0, deadline - time.monotonic())


def _now():
    return store.now_iso()


def _initial(review, manifest=None):
    manifest = manifest if isinstance(manifest, dict) else ledger.read_manifest(review)
    rid = manifest.get("reviewId")
    if not isinstance(rid, str) or not rid:
        raise ValueError("review-identity-required")
    return {
        "version": SCHEMA,
        "reviewId": rid,
        "state": "active",
        "stopId": None,
        "components": {name: {"state": "active"} for name in COMPONENTS},
    }


def _read(review, manifest=None):
    path = Path(review) / STATE_FILE
    if not path.exists() and not path.is_symlink():
        return _initial(review, manifest)
    fsutil.check_private_regular_file(
        path,
        max_bytes=1024 * 1024,
        private_error="private-stop-state-required",
        size_error="stop-state-too-large",
    )
    value = json.loads(path.read_text(encoding="utf-8"))
    initial = _initial(review, manifest)
    if (
        not isinstance(value, dict)
        or value.get("version") != SCHEMA
        or value.get("reviewId") != initial["reviewId"]
        or value.get("state") not in ("active", "stopping", "stopped", "incomplete")
        or not isinstance(value.get("components"), dict)
    ):
        raise ValueError("invalid-stop-state")
    for name in COMPONENTS:
        component = value["components"].get(name)
        if not isinstance(component, dict) or component.get("state") not in (
            "active",
            "pending",
            "stopping",
            "stopped",
            "incomplete",
        ):
            raise ValueError("invalid-stop-component")
    return value


def _write(review, value):
    value["updatedAt"] = _now()
    value["revision"] = value.get("revision", 0) + 1
    fsutil.atomic_write(
        Path(review) / STATE_FILE, json.dumps(value, ensure_ascii=False, indent=2) + "\n", prefix=".annotation-stop-"
    )


def _edit(review, change):
    with fsutil.flocked(Path(review) / LOCK_FILE, exclusive=True):
        value = _read(review)
        result = change(value)
        _write(review, value)
        return result if result is not None else value


def load(review):
    with fsutil.flocked(Path(review) / LOCK_FILE, exclusive=False):
        return _read(review)


def status(review, *, manifest=None):
    """Distinguish an interrupted stop from a coordinator that still holds its lock."""
    value = _read(review, manifest)
    if value["state"] != "stopping":
        return value
    try:
        with operation(review, deadline=time.monotonic(), create=False):
            value = _read(review, manifest)
    except FileNotFoundError:
        pass  # No coordinator holds the missing lock. Status queries leave the directory untouched.
    except OperationBusy:
        return _read(review, manifest)
    if value["state"] == "stopping":
        value.update(state="incomplete", incompleteReasons={"request": STOP_INTERRUPTED})
    return value


def public_snapshot(value):
    """Lifecycle state for a page, excluding process and receiver metadata."""
    components = {}
    for name in COMPONENTS:
        component = value["components"][name]
        public = components[name] = {"state": component["state"]}
        if component["state"] == "stopped":
            # Storages the reviewer accepted were never confirmed saving. The page must say so.
            for field in ("accepted", "acceptedAt"):
                if field in component:
                    public[field] = component[field]
            continue
        error = component.get("error")
        if isinstance(error, str):
            public["error"] = error
        failures = component.get("failures")
        if isinstance(failures, list):
            causes = list(
                dict.fromkeys(
                    item["code"] for item in failures if isinstance(item, dict) and isinstance(item.get("code"), str)
                )
            )
            if causes:
                public["causes"] = causes
        # Counts travel; the registrations they describe do not.
        for count in ("unconfirmed", "unseen"):
            if type(component.get(count)) is int:
                public[count] = component[count]
    reasons = {name: item["error"] for name, item in components.items() if "error" in item}
    if value.get("incompleteReasons", {}).get("request") == STOP_INTERRUPTED:
        reasons["request"] = STOP_INTERRUPTED
    history = value.get("saveAcceptances")
    return {
        "reviewId": value["reviewId"],
        "state": value["state"],
        "stopId": value["stopId"],
        "attempts": value.get("attempts", 0) if value["stopId"] else 0,
        "revision": value.get("revision", 0),
        "components": components,
        "incompleteReasons": reasons,
        # Counts and times only: which browser storages were accepted never becomes public.
        "saveAcceptances": [
            {"stopId": item["stopId"], "at": item["at"], "accepted": item["accepted"]}
            for item in history
            if isinstance(item, dict)
            and isinstance(item.get("stopId"), str)
            and isinstance(item.get("at"), str)
            and type(item.get("accepted")) is int
            and item["accepted"] > 0
        ]
        if isinstance(history, list)
        else [],
    }


def public_status(review, *, manifest=None):
    return public_snapshot(status(review, manifest=manifest))


def accepts_work(review, *, manifest=None):
    path = Path(review) / STATE_FILE
    if not path.exists() and not path.is_symlink():
        return True
    return _read(review, manifest)["state"] == "active"


def assert_accepts_work(review, *, manifest=None):
    if not accepts_work(review, manifest=manifest):
        raise ValueError("review-stopped: explicit start required")


def validate_timeout(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 60:
        raise ValueError("invalid-stop-timeout")
    return float(value)


def ready_for_http(state):
    return all(state["components"][name]["state"] == "stopped" for name in COMPONENTS if name != "http")


def begin(review, *, http=None):
    def change(value):
        if value["state"] == "stopped":
            return value
        if value["state"] == "active":
            hook_runtime = dict(value["components"]["hooks"])
            value.update(stopId=str(uuid.uuid4()), requestedAt=_now(), attempts=0)
            for name in COMPONENTS:
                value["components"][name] = {"state": "pending"}
            value["components"]["hooks"] = {**hook_runtime, "state": "pending"}
            value["components"]["gate"] = {"state": "stopped", "stoppedAt": _now()}
        value["attempts"] = int(value.get("attempts", 0)) + 1
        value["state"] = "stopping"
        value.pop("incompleteReasons", None)
        for name in COMPONENTS:
            component = value["components"][name]
            if component["state"] == "incomplete":
                component["state"] = "pending"
                for key in ("error", "failures", "detail", "unconfirmed", "unseen"):
                    component.pop(key, None)
        running = http if http is not None else value["components"]["http"]
        if running.get("state") != "stopped":
            value["components"]["http"] = {**running, "state": "stopping"}
        return value

    return _edit(review, change)


def mark(review, name, state, error=None, *, stop_id=None, **details):
    if name not in COMPONENTS or state not in ("stopping", "stopped", "incomplete"):
        raise ValueError("invalid-stop-transition")

    def change(value):
        if stop_id is not None and value["stopId"] != stop_id:
            return value
        if value["state"] == "active":
            raise ValueError("stop-not-requested")
        component = {**value["components"][name], **details, "state": state}
        if error:
            component["error"] = error
        else:
            component.pop("error", None)
        if name == "save" and state in ("stopping", "incomplete"):
            for key in ("failures", "detail", "unconfirmed", "unseen"):
                if key not in details:
                    component.pop(key, None)
        if state == "stopped":
            component.pop("failures", None)
            component.pop("detail", None)
            component.pop("unconfirmed", None)
            component.pop("unseen", None)
            component["stoppedAt"] = component.get("stoppedAt") or _now()
            if name == "save" and "accepted" not in details:
                component.pop("accepted", None)
                component.pop("acceptedAt", None)
                component.pop("acceptedBy", None)
            accepted = component.get("accepted")
            if name == "save" and type(accepted) is int and accepted > 0:
                # The components are rebuilt by the next start; what the reviewer accepted is not.
                history = value.setdefault("saveAcceptances", [])
                entry = {"stopId": value["stopId"], "at": component["acceptedAt"], "accepted": accepted}
                if not any(isinstance(item, dict) and item.get("stopId") == value["stopId"] for item in history):
                    history.append(entry)
                value["saveAcceptances"] = history[-ACCEPTANCE_HISTORY:]
        value["components"][name] = component
        components = value["components"]
        if any(components[item]["state"] == "incomplete" for item in COMPONENTS):
            value["state"] = "incomplete"
            value["incompleteReasons"] = {
                item: components[item]["error"] for item in COMPONENTS if components[item]["state"] == "incomplete"
            }
        elif all(components[item]["state"] == "stopped" for item in COMPONENTS):
            value["state"] = "stopped"
            value["stoppedAt"] = _now()
            value.pop("incompleteReasons", None)
        else:
            value["state"] = "stopping"
        return value

    return _edit(review, change)


def start(review):
    def change(value):
        if value["state"] == "stopped":
            # That stop confirmed these browser storages before its service exited. Their
            # pages cannot reach this review any more, so the next stop must not wait for them.
            # An unreadable registry is left for the next stop to report.
            with contextlib.suppress(OSError, ValueError):
                review_save.release_confirmed(review, value["reviewId"], value["stopId"])
        previous = value.get("stopId")
        hook_runtime = dict(value["components"]["hooks"])
        value.update(state="active", stopId=None, previousStopId=previous, startedAt=_now())
        value.pop("requestedAt", None)
        value.pop("stoppedAt", None)
        value.pop("incompleteReasons", None)
        value["components"] = {name: {"state": "active"} for name in COMPONENTS}
        value["components"]["hooks"] = {**hook_runtime, "state": "active"}
        return value

    return _edit(review, change)


def configure_hooks(review, configured):
    def change(value):
        component = value["components"]["hooks"]
        component.update(configured=bool(configured), tracked=True)
        component.setdefault("workers", [])
        return value

    return _edit(review, change)


def hook_started(review, pid, seq, event):
    if not ledger.read_manifest(review).get("reviewId"):
        return

    def change(value):
        component = value["components"]["hooks"]
        component.update(configured=True, tracked=True)
        workers = [worker for worker in component.get("workers", []) if worker.get("pid") != pid]
        workers.append({"pid": pid, "seq": seq, "event": event})
        component["workers"] = workers
        return value

    return _edit(review, change)


def hook_finished(review, pid):
    if not ledger.read_manifest(review).get("reviewId"):
        return

    def change(value):
        component = value["components"]["hooks"]
        component["workers"] = [worker for worker in component.get("workers", []) if worker.get("pid") != pid]
        return value

    return _edit(review, change)


def _live_waiters(review):
    live = []
    for path in Path(review).glob(ledger.WAIT_PREFIX + "*.json"):
        try:
            wait_mark = json.loads(path.read_text(encoding="utf-8"))
            pid = wait_mark.get("pid")
            if (
                not isinstance(pid, int)
                or isinstance(pid, bool)
                or pid <= 0
                or path.name != ledger.wait_file(Path(review), pid).name
            ):
                continue
            if ledger.pid_alive(pid):
                live.append(pid)
            else:
                path.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError):
            continue
    return sorted(set(live))


def _protect_save(review, deadline, server, browser_protocol_required, accept_unconfirmed=None):
    """accept_unconfirmed is the number of unanswered browser storages the reviewer chose to accept.

    It only ever settles storages that owe a receipt, and only when every one of them is a storage
    no page reconnected to and the count still matches. A page that failed to save, one that
    registered again, an unreadable registry or a page without the save protocol is not something
    a reviewer can accept.
    """
    state = load(review)
    try:
        rid = state["reviewId"]
        if server is not None and browser_protocol_required and not server.browser_save_protocol_available():
            mark(review, "save", "incomplete", "save-protection-upgrade-required")
            return
        registered = (
            bool(review_save.registered_pages(review, rid))
            if server is None
            else server.browser_saves.has_registered_pages(rid)
        )
        prior_save = state["components"]["save"]
        prior_accepted = (
            prior_save.get("accepted")
            if prior_save.get("state") == "stopped"
            and type(prior_save.get("accepted")) is int
            and prior_save.get("accepted") > 0
            else 0
        )
        # A browser can queue more changes while an incomplete stop leaves HTTP running.
        if prior_save["state"] == "stopped" and not registered:
            return
        mark(review, "save", "stopping")
        accepted = 0
        accepted_at = None
        if server is None:
            if registered:
                storages = len(set(review_save.registered_pages(review, rid).values()))
                if prior_accepted == storages and review_save.is_settled_for(review, rid, state["stopId"]):
                    accepted = prior_accepted
                    accepted_at = prior_save.get("acceptedAt") or _now()
                elif accept_unconfirmed != storages:
                    mark(
                        review,
                        "save",
                        "incomplete",
                        **review_save.unconfirmed("save-protection-unconfirmed", storages, storages),
                    )
                    return
                else:
                    accepted = review_save.accept_registered(review, rid, state["stopId"])
        else:
            failure = server.browser_saves.protect(
                rid,
                state["stopId"],
                remaining(deadline),
                accept=accept_unconfirmed,
                already_accepted=bool(prior_accepted),
            )
            if failure is not None and "accepted" not in failure:
                mark(review, "save", "incomplete", **failure)
                return
            accepted = failure["accepted"] if failure is not None else 0
            if failure is not None and failure.get("reused"):
                accepted_at = prior_save.get("acceptedAt") or _now()
            if not server.wait_for_writes(remaining(deadline)):
                mark(review, "save", "incomplete", "save-protection-timeout")
                return
        with fsutil.flocked(Path(review) / store.LOCK_FILE, exclusive=True, deadline=deadline):
            mark(
                review,
                "save",
                "stopped",
                protectedAt=_now(),
                **(
                    {"accepted": accepted, "acceptedAt": accepted_at or _now(), "acceptedBy": "reviewer"}
                    if accepted
                    else {}
                ),
            )
    except BlockingIOError:
        mark(review, "save", "incomplete", "save-protection-timeout")
    except (OSError, ValueError) as error:
        mark(review, "save", "incomplete", "save-protection-unavailable", detail=type(error).__name__)


def _coordinate_hooks(review, server, deadline):
    component = load(review)["components"]["hooks"]
    if component["state"] == "stopped":
        return
    if component.get("configured") and not component.get("tracked"):
        mark(review, "hooks", "incomplete", "background-hooks-unconfirmed")
        return
    if server is not None and not server.wait_for_hooks(remaining(deadline)):
        mark(review, "hooks", "incomplete", "background-hook-timeout")
        return
    while True:
        workers = load(review)["components"]["hooks"].get("workers", [])
        pids = sorted(
            {
                worker.get("pid")
                for worker in workers
                if type(worker.get("pid")) is int and worker["pid"] > 0 and ledger.pid_alive(worker["pid"])
            }
        )
        if not pids:
            mark(review, "hooks", "stopped", pids=[], workers=[])
            return
        left = remaining(deadline)
        if not left:
            mark(review, "hooks", "incomplete", "background-hook-running", pids=pids)
            return
        mark(review, "hooks", "stopping", pids=pids)
        time.sleep(min(0.05, left))


def _coordinate_waiters(review, deadline):
    if load(review)["components"]["waiters"]["state"] == "stopped":
        return
    while True:
        waiters = _live_waiters(review)
        if not waiters:
            mark(review, "waiters", "stopped", pids=[])
            return
        left = remaining(deadline)
        if not left:
            mark(review, "waiters", "incomplete", "waiter-exit-timeout", pids=waiters)
            return
        mark(review, "waiters", "stopping", pids=waiters)
        time.sleep(min(0.05, left))


def _coordinate_agent(review, deadline):
    if load(review)["components"]["agent"]["state"] == "stopped":
        return
    try:
        with wakeup.dispatch_lock(review, deadline=deadline):
            result = wakeup.cancel_review(review, deadline=deadline)
    except BlockingIOError:
        result = {"state": "incomplete", "error": "agent-dispatch-timeout"}
    except Exception as error:
        result = {"state": "incomplete", "error": "agent-cancel-unconfirmed", "detail": type(error).__name__}
    mark(
        review,
        "agent",
        result["state"],
        result.get("error"),
        **{k: v for k, v in result.items() if k not in ("state", "error")},
    )


def coordinate(review, *, deadline, server=None, browser_protocol_required=False, accept_unconfirmed=None):
    """Drain admitted work while the caller holds the review's operation lock."""
    state = load(review)
    if state["state"] == "stopped":
        return state
    _protect_save(review, deadline, server, browser_protocol_required, accept_unconfirmed)
    save_protected = load(review)["components"]["save"]["state"] == "stopped"
    if save_protected:
        _coordinate_waiters(review, deadline)
    _coordinate_hooks(review, server, deadline)
    if save_protected:
        _coordinate_agent(review, deadline)
    return load(review)


def http_stopped(review, stop_id):
    return mark(review, "http", "stopped", stop_id=stop_id)
