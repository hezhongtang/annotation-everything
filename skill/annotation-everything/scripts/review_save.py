"""Save receipts from browser storage contexts before the review service exits."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import NamedTuple

import fsutil
import ledger

PAGE_ID = re.compile(r"[0-9a-f]{32}")
REGISTRY = ".annotation-save-pages.json"
MAX_PAGES = 1024
NOT_RECONNECTED = "save-protection-not-reconnected"


def _groups(value):
    if not isinstance(value, dict) or len(value) > MAX_PAGES:
        raise ValueError("invalid-save-pages")
    for page_id, group in value.items():
        if (
            not PAGE_ID.fullmatch(page_id)
            or not isinstance(group, list)
            or len(group) != 2
            or not isinstance(group[0], str)
            or not isinstance(group[1], str)
            or not PAGE_ID.fullmatch(group[1])
        ):
            raise ValueError("invalid-save-pages")
    return {page_id: tuple(group) for page_id, group in value.items()}


SILENCE_SECONDS = 30
COUNTS = ("unconfirmed", "unseen", "active", "silent", "changed", "clearable")


class Registry(NamedTuple):
    pages: dict[str, tuple[str, str]]
    confirmed: dict[str, tuple[str, str]]
    stop_id: str | None
    changed: set[tuple[str, str]]


def _read(directory: Path, review_id: str) -> Registry:
    """Registered pages, settlement, stop id and storages with unresolved changes."""
    path = directory / REGISTRY
    try:
        fsutil.check_private_regular_file(
            path,
            max_bytes=256 * 1024,
            private_error="invalid-save-pages",
            size_error="invalid-save-pages",
        )
    except FileNotFoundError:
        return Registry({}, {}, None, set())
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("reviewId"), str)
        or not ledger.RID.fullmatch(value["reviewId"])
    ):
        raise ValueError("invalid-save-pages")
    if value["reviewId"] != review_id:
        # A rebuilt copy has a different browser queue and no registered pages.
        return Registry({}, {}, None, set())
    pages = _groups(value.get("pages"))
    dirty = value.get("dirty", [])
    if not isinstance(dirty, list) or any(not isinstance(key, str) or key not in pages for key in dirty):
        raise ValueError("invalid-save-pages")
    changed = {pages[key] for key in dirty}
    confirmed = value.get("confirmed")
    if confirmed is None:
        return Registry(pages, {}, None, changed)
    if not isinstance(confirmed, dict) or not isinstance(confirmed.get("stopId"), str) or not confirmed["stopId"]:
        raise ValueError("invalid-save-pages")
    return Registry(pages, _groups(confirmed.get("pages")), confirmed["stopId"], changed)


def offline_counts(directory, review_id):
    registry = _read(directory, review_id)
    count = len(set(registry.pages.values()))
    return {
        **unconfirmed("save-protection-unconfirmed", count, count),
        "changed": len(registry.changed),
        "clearable": count - len(registry.changed),
        "active": 0,
        "silent": 0,
    }


def _registry(review_id, pages, changed):
    value = {"reviewId": review_id, "pages": pages}
    if changed:
        value["dirty"] = [key for key, group in pages.items() if group in changed]
    return value


def registered_pages(directory: Path, review_id: str) -> dict[str, tuple[str, str]]:
    return _read(directory, review_id).pages


def unconfirmed(error: str, storages: int, never_reconnected: int) -> dict[str, object]:
    """Why a stop could not confirm browser storages, as counts only.

    Registrations that no page reconnected to in this service run belong to an earlier run.
    They are reported as such so that they are not mistaken for open tabs.
    """
    failure = {"error": error, "unconfirmed": storages, "unseen": never_reconnected}
    if never_reconnected:
        failure["failures"] = [{"code": NOT_RECONNECTED}]
    return failure


def accept_registered(directory: Path, review_id: str, stop_id: str) -> int:
    """Settle every registered page for this stop on the reviewer's say-so; returns the storages.

    Without a running service nothing can answer, so a stop that got here has counted all of them.
    """
    pages, _, _, changed = _read(directory, review_id)
    if changed:
        raise ValueError("unsaved-changes")
    fsutil.atomic_write(
        directory / REGISTRY,
        json.dumps({"reviewId": review_id, "pages": pages, "confirmed": {"stopId": stop_id, "pages": pages}}) + "\n",
        prefix=".annotation-save-pages-",
    )
    return len(set(pages.values()))


def is_settled_for(directory: Path, review_id: str, stop_id: str) -> bool:
    """Whether every currently registered page was already settled by stop_id."""
    registry = _read(directory, review_id)
    return (
        not registry.changed
        and bool(registry.pages)
        and registry.stop_id == stop_id
        and registry.pages == registry.confirmed
    )


def release_confirmed(directory: Path, review_id: str, stop_id: str) -> None:
    """A finished stop no longer waits for the browser storages it settled before the service exited.

    Their pages close after that exit and cannot deliver a closing notice, so the next start
    would otherwise keep asking them for a receipt. Only a registration that still matches its
    settlement is released: a page that registered again is not covered by it.
    """
    pages, confirmed, confirmed_stop, changed = _read(directory, review_id)
    if confirmed_stop != stop_id:
        return
    pages = {page_id: group for page_id, group in pages.items() if group in changed or confirmed.get(page_id) != group}
    fsutil.atomic_write(
        directory / REGISTRY,
        json.dumps(_registry(review_id, pages, changed)) + "\n",
        prefix=".annotation-save-pages-",
    )


class SaveConflict(Exception):
    """The receipt no longer matches an active save request for this page."""


class BrowserSaves:
    def __init__(self, directory: Path):
        self.directory = directory
        self._condition = threading.Condition()
        self._pages = None
        self._confirmed = {}
        self._confirmed_stop = None
        self._accepted_stop = None
        self._accepted_groups: set[tuple[str, str]] = set()
        self._request = None
        self._answers: dict[tuple[str, str], bool] = {}
        self._changed = set()
        self._failed = set()
        self._offered = {}
        self._last_seen: dict[str, float] = {}

    def _load(self, review_id):
        if self._pages is None:
            self._pages, self._confirmed, self._confirmed_stop, self._changed = _read(self.directory, review_id)
            self._failed = self._changed.copy()  # Prior failures need a fresh receipt after restart.
        return self._pages

    def has_registered_pages(self, review_id):
        with self._condition:
            return bool(self._load(review_id))

    def _store(self, review_id, pages, confirmed, changed=None):
        changed = (self._changed if changed is None else changed).intersection(pages.values())
        value = _registry(review_id, pages, changed)
        if confirmed:
            value["confirmed"] = {"stopId": self._confirmed_stop, "pages": confirmed}
        fsutil.atomic_write(self.directory / REGISTRY, json.dumps(value) + "\n", prefix=".annotation-save-pages-")
        self._changed = changed
        self._pages = pages
        self._confirmed = confirmed

    def _unconfirmed(self, page_id):
        """The confirmations left once a page closes or registers again."""
        return {key: group for key, group in self._confirmed.items() if key != page_id}

    def _unconfirmed_group(self, group):
        """The confirmations left once a browser storage reports queued changes."""
        return {key: value for key, value in self._confirmed.items() if value != group}

    def update(self, review_id, origin, body):
        page_id, group = body["pageId"], (origin, body["clientId"])
        with self._condition:
            pages = self._load(review_id)
            known = pages.get(page_id)
            if known is not None and known != group:
                raise SaveConflict
            if "saved" in body:
                if (
                    known is None
                    or self._request is None
                    or any(body[key] != self._request[key] for key in ("stopId", "token"))
                ):
                    raise SaveConflict
                self._last_seen[page_id] = time.monotonic()
                saved = self._answers.get(group, True) and body["saved"]
                changed = self._changed - {group} if saved else self._changed | {group}
                if changed != self._changed:
                    self._store(review_id, pages, self._unconfirmed_group(group), changed)
                if saved:
                    self._failed.discard(group)
                else:
                    self._failed.add(group)
                self._answers[group] = saved
                self._condition.notify_all()
                return None
            if body.get("closing"):
                # A page disappearing mid-request still owes a receipt. Without a
                # request, a clean close can release the registration.
                if (
                    known is not None
                    and known not in self._failed
                    and (self._request is None or self._answers.get(known) is True)
                ):
                    self._store(
                        review_id,
                        {key: value for key, value in pages.items() if key != page_id},
                        self._unconfirmed(page_id),
                    )
                    self._last_seen.pop(page_id, None)
                return None
            changed = bool(body.get("changed"))
            dirty = self._changed | {group} if changed else self._changed
            # Even if the group falls silent again, the old offer no longer describes it.
            for offered in self._offered.values():
                offered.discard(group)
            if known is None:
                if len(pages) >= MAX_PAGES:
                    raise ValueError("too-many-save-pages")
                # A registration made after a confirmation is not covered by it.
                confirmed = self._unconfirmed_group(group) if changed else self._unconfirmed(page_id)
                self._store(review_id, {**pages, page_id: group}, confirmed, dirty)
                self._accepted_groups.discard(group)
            elif changed:
                # Changes queued after this storage's receipt: an open request asks the
                # storage again, and a finished confirmation no longer covers this storage.
                confirmed = self._unconfirmed_group(group)
                if dirty != self._changed or confirmed != self._confirmed:
                    self._store(review_id, pages, confirmed, dirty)
                self._accepted_groups.discard(group)
            if changed:
                self._answers.pop(group, None)
            self._last_seen[page_id] = time.monotonic()
            return self._request if group not in self._answers else None

    def allows_write(self, origin, page_id, token):
        with self._condition:
            if self._request is None or token != self._request["token"]:
                return False
            group = self._pages.get(page_id)
            return group is not None and group[0] == origin and group not in self._answers

    def protect(self, review_id, stop_id, timeout, accept=None, already_accepted=False):
        """Accept only a previously counted selection, checked again under the receipt lock."""
        with self._condition:
            self._load(review_id)
            offered = self._offered
            started = time.monotonic()
            self._request = {"stopId": stop_id, "token": uuid.uuid4().hex}
            self._answers.clear()

            def answered():
                return False in self._answers.values() or set(self._pages.values()).issubset(self._answers)

            try:
                if self._condition.wait_for(answered, timeout) and False in self._answers.values():
                    return {"error": "save-protection-failed"}
                missing = set(self._pages.values()) - set(self._answers)
                cutoff = time.monotonic() - SILENCE_SECONDS
                seen = {self._pages[key] for key in self._last_seen}
                active = missing & {self._pages[key] for key, t in self._last_seen.items() if t >= cutoff}
                never = missing - seen
                silent = missing - never - active
                history = never - self._changed
                dirty = missing & self._changed
                choices = {"history": history, "silent": silent - dirty}
                selected = set()
                if isinstance(accept, dict):
                    kind = accept["kind"]
                    groups = choices[kind]
                    if len(groups) == accept["count"] and offered.get((stop_id, kind)) == groups:
                        selected = groups
                reused_accept = (
                    already_accepted
                    and bool(missing)
                    and never == missing
                    and self._accepted_stop == stop_id
                    and missing == self._accepted_groups
                )
                ordinary = never == missing and not dirty and (accept == len(missing) or reused_accept)
                if missing and not ordinary and selected != missing:
                    # Retire only the explicitly chosen historical registrations. A live page
                    # may still need to answer on this or a later stop.
                    cleared = selected & history
                    if cleared:
                        pages = {key: g for key, g in self._pages.items() if g not in cleared}
                        self._store(review_id, pages, {k: g for k, g in self._confirmed.items() if k in pages})
                        missing -= cleared
                        never -= cleared
                        history -= cleared
                    self._offered = {(stop_id, key): set(groups) for key, groups in choices.items()}
                    return {
                        **unconfirmed("save-protection-unconfirmed", len(missing), len(never)),
                        "active": len(active),
                        "silent": len(silent),
                        "changed": len(dirty),
                        "clearable": len(history),
                        **({"cleared": len(cleared)} if cleared else {}),
                    }
                # A current page confirms the shared storage for its browser and origin. Older
                # registrations in that storage can now be retired. Keep pages seen within 5s of
                # when this stop began (or during it) so early responders are not dropped before
                # the stop finishes. Pages of a storage nobody answered for stay registered until
                # the stop finishes.
                recent = started - 5
                current = {
                    key: group
                    for key, group in self._pages.items()
                    if (key in self._last_seen and self._last_seen[key] >= recent) or group in missing
                }
                self._last_seen = {key: self._last_seen[key] for key in current if key in self._last_seen}
                # What this stop settled, by a receipt or by the reviewer's acceptance. Its pages stay
                # registered until the stop finishes, because more changes can still arrive while HTTP
                # runs.
                self._confirmed_stop = stop_id
                if missing:
                    self._accepted_stop = stop_id
                    self._accepted_groups = set(missing)
                else:
                    self._accepted_stop = None
                    self._accepted_groups.clear()
                self._store(review_id, current, dict(current))
                if missing:
                    return {"accepted": len(missing), **({"reused": True} if reused_accept else {})}
                return None
            finally:
                if self._offered is offered:
                    self._offered = {}
                self._request = None
                self._answers.clear()
