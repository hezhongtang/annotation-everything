"""Save receipts from browser storage contexts before the review service exits."""

from __future__ import annotations

import hashlib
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
    page_only: set[str]
    history_offer: str | None = None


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
        return Registry({}, {}, None, set(), set())
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("reviewId"), str)
        or not ledger.RID.fullmatch(value["reviewId"])
    ):
        raise ValueError("invalid-save-pages")
    if value["reviewId"] != review_id:
        # A rebuilt copy has a different browser queue and no registered pages.
        return Registry({}, {}, None, set(), set())
    pages = _groups(value.get("pages"))
    dirty = value.get("dirty", [])
    if not isinstance(dirty, list) or any(not isinstance(key, str) or key not in pages for key in dirty):
        raise ValueError("invalid-save-pages")
    changed = {pages[key] for key in dirty}
    local = value.get("pageOnly", [])
    if not isinstance(local, list) or any(not isinstance(k, str) or pages.get(k) not in changed for k in local):
        raise ValueError("invalid-save-pages")
    confirmed = value.get("confirmed")
    if confirmed is None:
        return Registry(pages, {}, None, changed, set(local), value.get("historyOffer"))
    if not isinstance(confirmed, dict) or not isinstance(confirmed.get("stopId"), str) or not confirmed["stopId"]:
        raise ValueError("invalid-save-pages")
    return Registry(pages, _groups(confirmed.get("pages")), confirmed["stopId"], changed, set(local))


def protect_offline(directory, review_id, stop_id, accept, *, http_stopped):
    """Recheck a previous offline offer under the stop operation lock. Only counts leave the registry."""
    registry = _read(directory, review_id)
    pages = registry.pages
    groups = set(pages.values())
    clean = groups - registry.changed
    offer = hashlib.sha256(json.dumps([stop_id, sorted(clean)]).encode()).hexdigest()
    selected = (
        isinstance(accept, dict)
        and accept["kind"] == "history"
        and accept["count"] == len(clean)
        and registry.history_offer == offer
    )
    # A live but unreachable service may still be writing registrations. Only observe it.
    if http_stopped and clean:
        if selected and registry.changed:
            pages = {key: group for key, group in pages.items() if group not in clean}
        value = _registry(review_id, pages, registry.changed, registry.page_only)
        settled = not registry.changed and (selected or accept == len(groups))
        if settled:
            value["confirmed"] = {"stopId": stop_id, "pages": pages}
        elif not selected:
            value["historyOffer"] = offer
        fsutil.atomic_write(directory / REGISTRY, json.dumps(value) + "\n", prefix=".annotation-save-pages-")
        if settled:
            return {"accepted": len(groups)}
    count = len(set(pages.values()))
    return {
        **unconfirmed("save-protection-unconfirmed", count, count),
        "changed": len(registry.changed),
        "clearable": count - len(registry.changed),
        "active": 0,
        "silent": 0,
        **({"cleared": len(groups) - count} if count < len(groups) else {}),
    }


def _registry(review_id, pages, changed, page_only):
    value = {"reviewId": review_id, "pages": pages}
    if changed:
        value["dirty"] = [key for key, group in pages.items() if group in changed]
    if page_only:
        value["pageOnly"] = sorted(page_only)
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
    registry = _read(directory, review_id)
    if registry.stop_id != stop_id:
        return
    pages = {
        key: group
        for key, group in registry.pages.items()
        if group in registry.changed or registry.confirmed.get(key) != group
    }
    fsutil.atomic_write(
        directory / REGISTRY,
        json.dumps(_registry(review_id, pages, registry.changed, registry.page_only)) + "\n",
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
        self._drain_tokens = {}
        self._offered = {}
        self._last_seen: dict[str, float] = {}

    def _load(self, review_id):
        if self._pages is None:
            registry = _read(self.directory, review_id)
            self._pages, self._confirmed = registry.pages, registry.confirmed
            self._confirmed_stop, self._changed = registry.stop_id, registry.changed
            self._page_only = registry.page_only
            self._failed = self._changed.copy()  # Prior failures need a fresh receipt after restart.
        return self._pages

    def has_registered_pages(self, review_id):
        with self._condition:
            return bool(self._load(review_id))

    def _store(self, review_id, pages, confirmed, changed=None, page_only=None):
        changed = (self._changed if changed is None else changed).intersection(pages.values())
        page_only = self._page_only if page_only is None else page_only
        value = _registry(review_id, pages, changed, page_only)
        if confirmed:
            value["confirmed"] = {"stopId": self._confirmed_stop, "pages": confirmed}
        fsutil.atomic_write(self.directory / REGISTRY, json.dumps(value) + "\n", prefix=".annotation-save-pages-")
        self._changed = changed
        self._page_only = page_only
        self._pages = pages
        self._confirmed = confirmed

    def _unconfirmed(self, page_id):
        """The confirmations left once a page closes or registers again."""
        return {key: group for key, group in self._confirmed.items() if key != page_id}

    def _unconfirmed_group(self, group):
        """The confirmations left once a browser storage reports queued changes."""
        return {key: value for key, value in self._confirmed.items() if value != group}

    def update(self, review_id, origin, body, *, change_token=None):
        page_id, group = body["pageId"], (origin, body["clientId"])
        with self._condition:
            pages = self._load(review_id)
            known = pages.get(page_id)
            if known is not None and known != group:
                raise SaveConflict
            if "drained" in body:
                # A normal flush settles only this page's latest notice. It cannot answer a stop.
                if known is None or self._drain_tokens.get(page_id) != body["drained"]:
                    raise SaveConflict
                local = self._page_only - {page_id}
                outstanding = local | (self._drain_tokens.keys() - {page_id})
                changed = self._changed if any(pages[k] == group for k in outstanding) else self._changed - {group}
                self._store(review_id, pages, self._confirmed, changed, local)
                del self._drain_tokens[page_id]
                if group not in changed:
                    self._failed.discard(group)
                self._last_seen[page_id] = time.monotonic()
                return None
            if "saved" in body:
                if (
                    known is None
                    or self._request is None
                    or any(body[key] != self._request[key] for key in ("stopId", "token"))
                ):
                    raise SaveConflict
                self._last_seen[page_id] = time.monotonic()
                saved = self._answers.get(group, True) and body["saved"]
                if saved and any(pages[k] == group for k in self._page_only):
                    # An empty shared queue says nothing about another tab's in-memory edits.
                    raise SaveConflict
                changed = self._changed - {group} if saved else self._changed | {group}
                if changed != self._changed:
                    self._store(review_id, pages, self._unconfirmed_group(group), changed)
                if saved:
                    self._failed.discard(group)
                else:
                    self._failed.add(group)
                self._drain_tokens = {k: v for k, v in self._drain_tokens.items() if pages[k] != group}
                self._answers[group] = saved
                self._condition.notify_all()
                return None
            if body.get("closing"):
                # A page disappearing mid-request still owes a receipt. Without a
                # request, a clean close can release the registration.
                if (
                    known is not None
                    and known not in self._failed
                    and page_id not in self._page_only
                    and (self._request is None or self._answers.get(known) is True)
                ):
                    self._store(
                        review_id,
                        {key: value for key, value in pages.items() if key != page_id},
                        self._unconfirmed(page_id),
                    )
                    self._last_seen.pop(page_id, None)
                    self._drain_tokens.pop(page_id, None)
                return None
            changed = bool(body.get("changed"))
            dirty = self._changed | {group} if changed else self._changed
            local = self._page_only | {page_id} if body.get("pageOnly") else self._page_only
            # Even if the group falls silent again, the old offer no longer describes it.
            for offered in self._offered.values():
                offered.discard(group)
            if known is None:
                if len(pages) >= MAX_PAGES:
                    raise ValueError("too-many-save-pages")
                # A registration made after a confirmation is not covered by it.
                confirmed = self._unconfirmed_group(group) if changed else self._unconfirmed(page_id)
                self._store(review_id, {**pages, page_id: group}, confirmed, dirty, local)
                self._accepted_groups.discard(group)
            elif changed:
                # Changes queued after this storage's receipt: an open request asks the
                # storage again, and a finished confirmation no longer covers this storage.
                confirmed = self._unconfirmed_group(group)
                if dirty != self._changed or confirmed != self._confirmed or local != self._page_only:
                    self._store(review_id, pages, confirmed, dirty, local)
                self._accepted_groups.discard(group)
            if changed:
                self._answers.pop(group, None)
                self._drain_tokens[page_id] = change_token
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
