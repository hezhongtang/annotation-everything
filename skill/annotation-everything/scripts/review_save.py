"""Save receipts from browser storage contexts before the review service exits."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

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


def _read(directory: Path, review_id: str) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]], str | None]:
    """The registered pages, the pages one stop settled and that stop's id.

    A page is settled when a stop confirmed its saving or the reviewer accepted that it never would.
    """
    path = directory / REGISTRY
    try:
        fsutil.check_private_regular_file(
            path,
            max_bytes=256 * 1024,
            private_error="invalid-save-pages",
            size_error="invalid-save-pages",
        )
    except FileNotFoundError:
        return {}, {}, None
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("reviewId"), str)
        or not ledger.RID.fullmatch(value["reviewId"])
    ):
        raise ValueError("invalid-save-pages")
    if value["reviewId"] != review_id:
        # A rebuilt copy has a different browser queue and no registered pages.
        return {}, {}, None
    confirmed = value.get("confirmed")
    if confirmed is None:
        return _groups(value.get("pages")), {}, None
    if not isinstance(confirmed, dict) or not isinstance(confirmed.get("stopId"), str) or not confirmed["stopId"]:
        raise ValueError("invalid-save-pages")
    return _groups(value.get("pages")), _groups(confirmed.get("pages")), confirmed["stopId"]


def registered_pages(directory: Path, review_id: str) -> dict[str, tuple[str, str]]:
    return _read(directory, review_id)[0]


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
    pages = registered_pages(directory, review_id)
    fsutil.atomic_write(
        directory / REGISTRY,
        json.dumps({"reviewId": review_id, "pages": pages, "confirmed": {"stopId": stop_id, "pages": pages}}) + "\n",
        prefix=".annotation-save-pages-",
    )
    return len(set(pages.values()))


def is_settled_for(directory: Path, review_id: str, stop_id: str) -> bool:
    """Whether every currently registered page was already settled by stop_id."""
    pages, confirmed, confirmed_stop = _read(directory, review_id)
    return bool(pages) and confirmed_stop == stop_id and pages == confirmed


def release_confirmed(directory: Path, review_id: str, stop_id: str) -> None:
    """A finished stop no longer waits for the browser storages it settled before the service exited.

    Their pages close after that exit and cannot deliver a closing notice, so the next start
    would otherwise keep asking them for a receipt. Only a registration that still matches its
    settlement is released: a page that registered again is not covered by it.
    """
    pages, confirmed, confirmed_stop = _read(directory, review_id)
    if confirmed_stop != stop_id:
        return
    pages = {page_id: group for page_id, group in pages.items() if confirmed.get(page_id) != group}
    fsutil.atomic_write(
        directory / REGISTRY,
        json.dumps({"reviewId": review_id, "pages": pages}) + "\n",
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
        self._last_seen: dict[str, float] = {}

    def _load(self, review_id):
        if self._pages is None:
            self._pages, self._confirmed, self._confirmed_stop = _read(self.directory, review_id)
        return self._pages

    def has_registered_pages(self, review_id):
        with self._condition:
            return bool(self._load(review_id))

    def _store(self, review_id, pages, confirmed):
        value = {"reviewId": review_id, "pages": pages}
        if confirmed:
            value["confirmed"] = {"stopId": self._confirmed_stop, "pages": confirmed}
        fsutil.atomic_write(self.directory / REGISTRY, json.dumps(value) + "\n", prefix=".annotation-save-pages-")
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
                self._answers[group] = self._answers.get(group, True) and body["saved"]
                self._condition.notify_all()
                return None
            if body.get("closing"):
                # A page disappearing mid-request still owes a receipt. Without a
                # request, a clean close can release the registration.
                if known is not None and (self._request is None or self._answers.get(known) is True):
                    self._store(
                        review_id,
                        {key: value for key, value in pages.items() if key != page_id},
                        self._unconfirmed(page_id),
                    )
                    self._last_seen.pop(page_id, None)
                return None
            changed = bool(body.get("changed"))
            if known is None:
                if len(pages) >= MAX_PAGES:
                    raise ValueError("too-many-save-pages")
                # A registration made after a confirmation is not covered by it.
                confirmed = self._unconfirmed_group(group) if changed else self._unconfirmed(page_id)
                self._store(review_id, {**pages, page_id: group}, confirmed)
                self._accepted_groups.discard(group)
            elif changed:
                # Changes queued after this storage's receipt: an open request asks the
                # storage again, and a finished confirmation no longer covers this storage.
                confirmed = self._unconfirmed_group(group)
                if confirmed != self._confirmed:
                    self._store(review_id, pages, confirmed)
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
        """An unreachable registered browser storage keeps the save component incomplete.

        Returns None once every registered browser storage confirmed. Otherwise it returns the
        error and, when storages did not answer, how many owe a receipt and how many of them no
        page reconnected to in this service run.

        accept is the number of unanswered storages the reviewer saw and chose to accept. It
        settles them only when every one of them is a storage no page reconnected to in this run,
        and the count still matches. A page that registered again keeps its receipt. The result
        says how many were accepted instead of confirmed.
        """
        with self._condition:
            self._load(review_id)
            started = time.monotonic()
            self._request = {"stopId": stop_id, "token": uuid.uuid4().hex}
            self._answers.clear()

            def answered():
                return False in self._answers.values() or set(self._pages.values()).issubset(self._answers)

            try:
                if self._condition.wait_for(answered, timeout) and False in self._answers.values():
                    return {"error": "save-protection-failed"}
                missing = set(self._pages.values()) - set(self._answers)
                reconnected = {self._pages[key] for key in self._last_seen}
                never = missing - reconnected
                reused_accept = (
                    already_accepted
                    and bool(missing)
                    and never == missing
                    and self._accepted_stop == stop_id
                    and missing == self._accepted_groups
                )
                # A page that registered in this run still owes a receipt. Accepting is only for
                # storages that never came back, and only for exactly the number the reviewer saw.
                if missing and (never != missing or (accept != len(missing) and not reused_accept)):
                    return unconfirmed("save-protection-unconfirmed", len(missing), len(never))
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
                self._request = None
                self._answers.clear()
