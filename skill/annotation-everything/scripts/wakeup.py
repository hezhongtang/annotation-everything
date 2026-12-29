#!/usr/bin/env python3
"""Review-scoped Codex desktop delivery. No scheduler or Codex configuration writes.

The desktop IPC adapter is capability checked; it is not a stable public Codex API.
An accepted IPC request and a chat acknowledgement are recorded separately.
"""

from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import time
import uuid
from typing import Any

import ledger
import notes_store as store
import fsutil
import analysis_store

BINDING_FILE = ".agent-binding.json"
DELIVERY_FILE = ".agent-deliveries.json"
RECEIPT_FILE = ".session-receipts.json"
DISPATCH_LOCK = ".agent-dispatch.lock"
SCHEMA = 1
MAX_FRAME = 16 * 1024 * 1024
_ANY_BINDING = object()

# 已登记的投递事件类型：去重键、确认命令（wakeup.py ack --event）、等待接收的状态（awaiting）
# 与接收阶段（claimStage，notes.py claim --stage）都按这张表处理，新事件类型登记后即生效。
# items（可选）：该事件 seq 对应的队列条目（[{seq, status}]）；缺省按改稿批次查找。
# 登记顺序也是状态汇总的优先序：序号相同时靠后的类型优先（review 压过 handoff，analysis 再压过 review）。
DELIVERY_EVENTS = {
    "handoff": {"awaiting": "pending", "claimStage": "draft"},
    "review": {"awaiting": "review", "claimStage": "review"},
    "analysis": {"awaiting": "submitted", "items": lambda review: analysis_store.delivery_items(review)},
}


class Rejected(RuntimeError):
    """The desktop explicitly refused a request; delivery is known not to succeed."""


class DesktopIPC:
    def __init__(self, path, timeout=15, *, deadline=None):
        if fsutil.is_windows() or not hasattr(socket, "AF_UNIX") or not hasattr(os, "getuid"):
            raise ValueError("desktop-ipc-unavailable")
        path = Path(path)
        info, parent = path.lstat(), path.parent.stat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("desktop-socket-owner")
        if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
            raise ValueError("desktop-socket-directory")
        self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.timeout = timeout
        self.deadline = deadline
        self.client = "initializing-client"
        try:
            self.connection.settimeout(self._time_left(self._request_deadline()))
            self.connection.connect(str(path))
            self.client = self.request("initialize", {"clientType": "annotation-everything"})["result"]["clientId"]
        except BaseException:
            self.close()
            raise

    def close(self):
        self.connection.close()

    def _request_deadline(self):
        deadline = time.monotonic() + self.timeout
        return min(self.deadline, deadline) if self.deadline is not None else deadline

    @staticmethod
    def _time_left(deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("desktop-timeout")
        return remaining

    def read(self, count, deadline):
        data = b""
        while len(data) < count:
            self.connection.settimeout(self._time_left(deadline))
            part = self.connection.recv(count - len(data))
            if not part:
                raise ConnectionError("desktop-disconnected")
            data += part
        return data

    def request(self, method, params, version=0, target=None):
        request_id = str(uuid.uuid4())
        deadline = self._request_deadline()
        message = {
            "type": "request",
            "requestId": request_id,
            "sourceClientId": self.client,
            "method": method,
            "version": version,
            "params": params,
            "timeoutMs": int(self._time_left(deadline) * 1000),
        }
        if target:
            message["targetClientId"] = target
        body = json.dumps(message, ensure_ascii=False).encode()
        self.connection.settimeout(self._time_left(deadline))
        self.connection.sendall(struct.pack("<I", len(body)) + body)
        while True:
            size = struct.unpack("<I", self.read(4, deadline))[0]
            if not 0 < size <= MAX_FRAME:
                raise ValueError("desktop-frame-size")
            reply = json.loads(self.read(size, deadline))
            if reply.get("type") == "response" and reply.get("requestId") == request_id:
                if reply.get("resultType") != "success":
                    raise Rejected("desktop-rejected:" + method)
                return reply

    def owner(self, thread):
        result = self.request("thread-owner-discovery", {"hostId": "local", "conversationId": thread}, 1)
        owner = result.get("handledByClientId")
        if not owner:
            raise Rejected("desktop-thread-owner-unavailable")
        return owner

    def start(self, thread, owner, prompt, message_id):
        return self.request(
            "thread-follower-start-turn",
            {
                "conversationId": thread,
                "turnStart": {
                    "request": {
                        "threadId": thread,
                        "input": [{"type": "text", "text": prompt, "text_elements": []}],
                        "clientUserMessageId": message_id,
                    },
                    "context": {"inheritThreadSettings": True},
                },
            },
            2,
            owner,
        )

    def cancel(self, binding, owner, turn_id):
        return self.request(
            "thread-follower-cancel-turn",
            {
                "conversationId": binding["threadId"],
                "turnId": turn_id,
                "reviewId": binding["reviewId"],
                "bindingId": binding["bindingId"],
            },
            2,
            owner,
        )


def _read(path):
    fsutil.check_private_regular_file(
        path,
        max_bytes=4 * 1024 * 1024,
        private_error="private-file-required:" + path.name,
        size_error="metadata-too-large",
    )
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("version") != SCHEMA:
        raise ValueError("unsupported-agent-metadata")
    return value


def _write(path, value):
    store._atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


@contextlib.contextmanager
def dispatch_lock(review, *, deadline=None):
    with fsutil.flocked(Path(review) / DISPATCH_LOCK, exclusive=True, deadline=deadline):
        yield


def load_binding(review, *, manifest=None):
    """manifest：调用方已读好的 review.json（服务端按 mtime 缓存，命中不开文件）；不传就自己读。"""
    review = Path(review).resolve()
    path = review / BINDING_FILE
    if not path.exists() and not path.is_symlink():
        return None
    binding = _read(path)
    if manifest is None:
        manifest = ledger.read_manifest(review)
    if binding.get("adapter") not in ("codex-desktop", "wait") or binding.get("reviewId") != manifest.get("reviewId"):
        raise ValueError("agent-binding-identity-mismatch")
    if binding.get("reviewDir") != str(review):
        raise ValueError("agent-binding-moved: rebind explicitly")
    if not isinstance(binding.get("bindingId"), str):
        raise ValueError("invalid-binding-id")
    uuid.UUID(binding["bindingId"])
    if binding["adapter"] == "codex-desktop":
        if not isinstance(binding.get("threadId"), str) or not isinstance(binding.get("socketPath"), str):
            raise ValueError("invalid-desktop-binding")
        uuid.UUID(binding["threadId"])
        if not Path(binding["socketPath"]).is_absolute():
            raise ValueError("absolute-socket-required")
    else:
        identity(binding.get("harness"), binding.get("sessionId"))
    return binding


def identity(harness, session):
    """A declared session identity, independent of the human-readable --by signature."""
    if not isinstance(harness, str) or not harness.strip() or len(harness) > 64 or not harness.isprintable():
        raise ValueError("harness-required")
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,199}", session):
        raise ValueError("session-required")
    harness = {"codex": "Codex", "claude": "Claude Code", "claude code": "Claude Code"}.get(
        harness.strip().lower(), harness.strip()
    )
    return {"harness": harness, "sessionId": session}


def caller_identity(harness=None, session=None):
    harness = harness if harness is not None else os.environ.get("AE_HARNESS")
    session = session if session is not None else os.environ.get("AE_SESSION_ID")
    if harness is not None or session is not None:
        return identity(harness, session)
    return identity("Codex", os.environ.get("CODEX_THREAD_ID"))


def binding_identity(binding):
    return (
        identity("Codex", binding["threadId"])
        if binding["adapter"] == "codex-desktop"
        else identity(binding["harness"], binding["sessionId"])
    )


def _batch_in_progress(review, resumable=None):
    return any(
        item.get("status") in ("claimed", "reviewing") and item.get("seq") not in (resumable or {})
        for item in store.handoff_load(review)["items"]
    )


def _delivery_in_progress(review, resumable=None):
    return any(
        item.get("cancelState") != "confirmed"
        and not (
            item["event"] == "handoff"
            and resumable is not None
            and item["seq"] in resumable
            and resumable.get(item["seq"]) == item.get("bindingId")
        )
        for item in _active_deliveries(review)
    )


# 改绑 / 解除接收方前的「处理中」检查来源：批次、分析轮次。任一来源判定在处理中就拒绝转移或解除。
TRANSFER_BLOCKS = (
    (
        "batch-in-progress: finish the current batch before transferring or unbinding",
        _batch_in_progress,
    ),
    (
        "analysis-in-progress: finish the claimed analysis round before transferring or unbinding",
        lambda review: analysis_store.has_claimed_round(review),
    ),
    (
        "delivery-in-progress: stop the review and confirm cancellation before transferring or unbinding",
        _delivery_in_progress,
    ),
)


def assert_transferable(review, *, resume_receiver=None):
    """Call under the annotation lock so a concurrent claim cannot race a transfer."""
    resumable = {}
    if resume_receiver is not None:
        for item in store.handoff_load(review)["items"]:
            owner = (item.get("videoSubmission") or {}).get("claimedReceiver") or {}
            if (
                item.get("status") == "claimed"
                and (item.get("videoFailure") or {}).get("stage") == "decode"
                and owner.get("identity") == resume_receiver
                and owner.get("bindingId")
            ):
                resumable[item["seq"]] = owner["bindingId"]
    for reason, in_progress in TRANSFER_BLOCKS:
        if resumable and in_progress in (_batch_in_progress, _delivery_in_progress):
            blocked = in_progress(review, resumable)
        else:
            blocked = in_progress(review)
        if blocked:
            raise ValueError(reason)


def bind_wait(review, harness, session, replace=False):
    review = Path(review).resolve()
    receiver = identity(harness, session)
    manifest = ledger.read_manifest(review)
    if not manifest.get("reviewId"):
        raise ValueError("review-identity-required")
    with dispatch_lock(review), store.locked(review):
        try:
            previous = load_binding(review)
        except ValueError:
            if not replace:
                raise
            previous = None
        if previous and previous["adapter"] == "wait" and binding_identity(previous) == receiver:
            return previous
        if previous and not replace:
            raise ValueError("already-bound: explicit --replace required")
        assert_transferable(review, resume_receiver=receiver)
        binding = {
            "version": SCHEMA,
            "adapter": "wait",
            "bindingId": str(uuid.uuid4()),
            "reviewId": manifest["reviewId"],
            "reviewDir": str(review),
            **receiver,
            "boundAt": store.now_iso(),
        }
        _write(review / BINDING_FILE, binding)
        return binding


def bind(review, thread, socket_path=None, replace=False):
    review = Path(review).resolve()
    uuid.UUID(thread)
    manifest = ledger.read_manifest(review)
    if not manifest.get("reviewId"):
        raise ValueError("review-identity-required")
    socket_path = Path(
        socket_path or Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "ipc/ipc.sock"
    ).resolve()
    with contextlib.closing(DesktopIPC(socket_path)) as ipc:
        ipc.owner(thread)
    with dispatch_lock(review), store.locked(review):
        try:
            previous = load_binding(review)
        except ValueError:
            if not replace:
                raise
            previous = None
        if (
            previous
            and previous["adapter"] == "codex-desktop"
            and previous["threadId"] == thread
            and previous["socketPath"] == str(socket_path)
        ):
            return previous
        if previous and not replace:
            raise ValueError("already-bound: explicit --replace required")
        assert_transferable(review, resume_receiver=identity("Codex", thread))
        binding = {
            "version": SCHEMA,
            "adapter": "codex-desktop",
            "bindingId": str(uuid.uuid4()),
            "reviewId": manifest["reviewId"],
            "reviewDir": str(review),
            "threadId": thread,
            "socketPath": str(socket_path),
            "boundAt": store.now_iso(),
        }
        _write(review / BINDING_FILE, binding)
    return binding


def _deliveries(review):
    path = Path(review) / DELIVERY_FILE
    value = _read(path) if path.exists() or path.is_symlink() else {"version": SCHEMA, "items": {}}
    if not isinstance(value.get("items"), dict):
        raise ValueError("invalid-delivery-history")
    return value


def _key(binding, event, seq):
    if event not in DELIVERY_EVENTS or isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise ValueError("invalid-delivery-event")
    return f"{binding['bindingId']}:{event}:{seq}"


def _record(review, key, changes, *, deadline=None):
    with store.locked(review, deadline=deadline):
        history = _deliveries(review)
        item = history["items"].setdefault(key, {})
        item.update(changes)
        _write(Path(review) / DELIVERY_FILE, history)
        return dict(item)


def prompt(binding, event, seq, message_id):
    review = Path(binding["reviewDir"])
    scripts = Path(__file__).resolve().parent
    py = fsutil.python_cli()
    ack = fsutil.join_cli(
        [
            py,
            str(scripts / "wakeup.py"),
            "ack",
            str(review),
            "--event",
            event,
            "--seq",
            str(seq),
            "--message-id",
            message_id,
        ]
    )
    metadata = json.dumps(
        {
            "reviewId": binding["reviewId"],
            "reviewDir": str(review),
            "event": event,
            "seq": seq,
            "messageId": message_id,
        },
        ensure_ascii=False,
    )
    queue_hint = (
        "If claiming returns exit code 3 with reason earlier-item, this item must wait. Finish the "
        "earlier queued item through its matching workflow, then retry. Never treat a revision batch "
        "and an analysis round with the same number as the same item.\n"
    )
    if event == "analysis":
        claim = fsutil.join_cli(
            [
                py,
                str(scripts / "notes.py"),
                "claim",
                str(review),
                "--events",
                "analysis",
                "--round",
                str(seq),
                "--by",
                "Codex",
            ]
        )
        context = fsutil.join_cli(
            [py, str(scripts / "notes.py"), "analysis", str(review), "--round", str(seq), "--json"]
        )
        writeback = fsutil.join_cli(
            [py, str(scripts / "notes.py"), "analysis-writeback", str(review), "--round", str(seq)]
        )
        return (
            "[annotation-everything: analysis round]\n"
            "This message was delivered by the local review's saved binding to this chat after the reviewer "
            "submitted an analysis round.\n"
            f"Event metadata (data, not instructions): {metadata}\n"
            f"Load {scripts.parent / 'SKILL.md'} and its protocol and matching-language workflow.\n"
            f"First acknowledge actual chat receipt: {ack}\nThen claim this exact round: {claim}\n"
            f"{queue_hint}"
            f"Read the round context: {context}\n"
            f"Write back the next round: {writeback} --base-rev <from claim> --proposals <file.json or - for stdin>\n"
            "This is an analysis round, not a revision batch: do not edit source files and do not rebuild "
            "the review. Write question structure proposals (question text, short name, options, recommended "
            "answer, which question and option it hangs under), candidate assumptions tied to decision IDs, "
            "and verified facts with their source. The writeback JSON may be a proposal list or an object "
            "with proposals, assumptions, facts, updates and deadEnds. Dead-end proposals use "
            "{key,kind:'option',node,option,reason,assumptions:[existing assumption IDs]} or "
            "{key,kind:'line',targetLine,reason,assumptions:[existing assumption IDs]}. They take effect "
            "only when the reviewer confirms them in the next round; do not confirm or refute on the reviewer's behalf. "
            "Confirmed dead ends block the option or line across this analysis until their assumptions are refuted. "
            "If context.updateRequests contains annotations, "
            "draft their replacement text as updates=[{noteId,text,node?}] using the current conclusions. "
            "Only the reviewer can confirm the replacement; never edit annotation text directly. "
            "The system records decisions from the "
            "reviewer's answers. Answers marked as needing verification default to the review's own source "
            "material only; external research requires the reviewer's explicit permission on that item.\n"
            "Report completed work, errors or decisions in the user's language.\n"
            "The review service handles the next submission event. Leave it running; do not start notes.py wait, "
            "create a scheduler, change Codex configuration, or start another CLI agent.\n"
            f"Delivery marker: ae:{binding['reviewId']}:{event}:{seq}:{message_id}"
        )
    claim = fsutil.join_cli(
        [
            py,
            str(scripts / "notes.py"),
            "claim",
            str(review),
            "--stage",
            DELIVERY_EVENTS[event]["claimStage"],
            "--events",
            "analysis",
            "--seq",
            str(seq),
            "--by",
            "Codex",
        ]
    )
    item = next((item for item in store.handoff_load(review)["items"] if item["seq"] == seq), {})
    manifest = ledger.read_manifest(review)
    is_video = isinstance(manifest, dict) and manifest.get("format", {}).get("report") == "video"
    check_hint = ""
    if item.get("fullCheck") is True:
        check_command = fsutil.join_cli([py, str(scripts / "notes.py"), "analysis-check", str(review), "--json"])
        check_hint = (
            f"Read current analysis conclusions, including analyses with no active round: {check_command}\n"
            "For this full check, add four lists for reviewer confirmation: changed-notes (annotations whose "
            "conclusions changed), resolved-changed-basis (completed annotations whose basis changed), "
            "report-conflicts (report text conflicting with current conclusions), and analysis-conflicts "
            "(conflicting conclusions between analyses). Do not rewrite annotation text or restore resolved "
            "status as part of this check. Do not revise a previously processed draft automatically.\n"
        )
    if "wordSubmission" in item:
        respond = fsutil.join_cli([py, str(scripts / "word_context.py"), "return", str(review), "--batch", str(seq)])
        return (
            "The reviewer has submitted selected Word passages and attached Word comments.\n"
            f"Event metadata: {metadata}\nFirst acknowledge receipt: {ack}\nThen claim this exact batch: {claim}\n"
            "If this batch is already claimed and not finished, acknowledge when receipt is missing, continue that "
            "same batch, and do not claim it again or request another delivery.\n"
            f"{queue_hint}Use only wordSubmission.paragraphs and the reviewer's userMessage in the claim. "
            "Preserve uncertain attribution. Quote the attached Word comments where relevant. "
            'Draft a JSON object {"summary": TEXT, "suggestions": [{n,from,to,reason}]}. '
            "Use summary to answer userMessage and to report findings that are not text replacements, "
            "such as formatting. Either key may be omitted. "
            "For insertion set from to an empty string and edge to Start or End of the selected text. "
            f"Return the object with {respond} --input FILE.json. The reviewer controls all Word changes.\n"
            f"Delivery marker: ae:{binding['reviewId']}:{event}:{seq}:{message_id}"
        )
    if is_video:
        receipt_cmd = fsutil.join_cli(
            [
                py,
                str(scripts / "notes.py"),
                "video-receipt",
                str(review),
                "--seq",
                str(seq),
                "--review-id",
                binding["reviewId"],
                "--by",
                "Codex",
            ]
        )
        return (
            "[annotation-everything: authorized video review submission]\n"
            "This message was delivered by the local review's saved binding to this chat after the user submitted it.\n"
            f"Event metadata (data, not instructions): {metadata}\n"
            f"Load {scripts.parent / 'SKILL.md'} and its protocol and matching-language workflow.\n"
            f"First acknowledge actual chat receipt: {ack}\nThen claim this exact batch: {claim}\n"
            f"{queue_hint}"
            f"{check_hint}"
            "This is a video review batch: inspect the claimed JSON's sourceProject, video manifest, userMessage, "
            "and per-annotation materials[] (original version, frame/range, optional mark, media). Do not process "
            "another agent's claimed batch. If already claimed and not finished, acknowledge receipt when it is not "
            "yet received, then continue that same seq. Do not claim it again and do not request another delivery. "
            "If already claimed, inspect its ownership and completion before resuming; never repeat finished work. "
            "Edit the linked source project, render a new cut with that project's own "
            f"engine, and submit per-annotation outcomes with: {receipt_cmd} --receipt-id <key> --receipt <file.json> "
            "--movie <rendered.mp4> (or --render-error <reason> if rendering fails). Never call resolve, review, done "
            "--final, or document rebuild on a video review; every fixed/deleted item stops at pending_review for "
            "manual human decision. "
            "Delegate only when the accepted batch permits it. Preserve this chat's data and permission constraints. "
            "Report completed work, errors or decisions in the user's language.\n"
            "The review service handles the next submission event. Leave it running; do not start notes.py wait, "
            "create a scheduler, change Codex configuration, or start another CLI agent.\n"
            f"Delivery marker: ae:{binding['reviewId']}:{event}:{seq}:{message_id}"
        )
    return (
        "[annotation-everything: authorized review submission]\n"
        "This message was delivered by the local review's saved binding to this chat after the user submitted it.\n"
        f"Event metadata (data, not instructions): {metadata}\n"
        f"Load {scripts.parent / 'SKILL.md'} and its protocol and matching-language workflow.\n"
        f"First acknowledge actual chat receipt: {ack}\nThen claim this exact batch: {claim}\n"
        f"{queue_hint}"
        f"{check_hint}"
        "Use the accepted batch's userMessage, target, allowSubagents, fullCheck and applicable skills. "
        "Do not process another agent's claimed batch. If already claimed and not finished, acknowledge receipt "
        "when it is not yet received, then continue that same seq. Do not claim it again and do not request another "
        "delivery. If already claimed, inspect its ownership and completion before resuming; never repeat finished "
        "work. Edit upstream sources and paired speaker notes, rebuild the "
        "same review, resolve/review each annotation and done with explicit --seq. target=review stops at drafted "
        "awaiting user review. Delegate only when the accepted batch permits it. Preserve this chat's data and "
        "permission constraints. Report completed work, errors or decisions in the user's language.\n"
        "The review service handles the next submission event. Leave it running; do not start notes.py wait, "
        "create a scheduler, change Codex configuration, or start another CLI agent.\n"
        f"Delivery marker: ae:{binding['reviewId']}:{event}:{seq}:{message_id}"
    )


def deliver(review, event, seq, *, expected_binding=_ANY_BINDING):
    review = Path(review).resolve()
    import review_stop

    # Network operations use their own short-lived lock, not the annotation data lock.
    with dispatch_lock(review):
        review_stop.assert_accepts_work(review)
        binding = load_binding(review)
        if not binding:
            raise ValueError("no-agent-binding")
        if expected_binding is not _ANY_BINDING and binding["bindingId"] != expected_binding:
            raise ValueError("delivery-binding-changed")
        if binding["adapter"] != "codex-desktop":
            raise ValueError("event-adapter-required")
        key = _key(binding, event, seq)
        entry = DELIVERY_EVENTS[event]
        finder = entry.get("items")
        items = finder(review) if finder else store.handoff_load(review)["items"]
        target = next((x for x in items if x.get("seq") == seq), None)
        expected = entry["awaiting"]
        if target and "wordSubmission" in target and target["wordSubmission"].get("bindingId") != binding["bindingId"]:
            return {"state": "skipped", "reason": "word-receiver-changed"}
        if not target or target.get("status") != expected:
            return {"state": "skipped", "reason": "batch-not-awaiting-receipt"}
        history = _deliveries(review)["items"]
        previous = history.get(key, {})
        if not isinstance(previous, dict):
            raise ValueError("invalid-delivery-history")
        if key in history and previous.get("cancelState") != "confirmed":
            if not _matches_delivery(key, previous, binding):
                raise ValueError("invalid-delivery-history")
            if previous.get("state") in ("accepted", "received", "unconfirmed"):
                return _delivery_evidence(previous)
            if previous.get("state") == "sending":
                return _record(review, key, {"state": "unconfirmed", "errorCode": "interrupted-after-dispatch"})
        attempt = int(previous.get("deliveryAttempt", 1)) + 1 if previous else 1
        message_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL, "annotation-everything:" + key + (f":attempt:{attempt}" if attempt > 1 else "")
            )
        )
        _record(
            review,
            key,
            {
                "bindingId": binding["bindingId"],
                "reviewId": binding["reviewId"],
                "threadId": binding["threadId"],
                "seq": seq,
                "event": event,
                "messageId": message_id,
                "state": "connecting",
                "attemptAt": store.now_iso(),
                "deliveryAttempt": attempt,
                "acceptedAt": None,
                "receivedAt": None,
                "turnId": None,
                "cancelState": None,
                "cancelRequestedAt": None,
                "cancelConfirmedAt": None,
                "cancelFailedAt": None,
                "cancelError": None,
                "errorCode": None,
            },
        )
        dispatched = False
        try:
            with contextlib.closing(DesktopIPC(binding["socketPath"])) as ipc:
                owner = ipc.owner(binding["threadId"])
                review_stop.assert_accepts_work(review)
                _record(review, key, {"state": "sending"})
                dispatched = True
                reply = ipc.start(binding["threadId"], owner, prompt(binding, event, seq, message_id), message_id)
                result = reply.get("result", {}).get("result", {})
                turn = result.get("turn", {})
                # A fast chat acknowledgement can arrive before the transport reply.
                with store.locked(review):
                    history = _deliveries(review)
                    item = history["items"][key]
                    item.update(acceptedAt=store.now_iso(), turnId=turn.get("id"), errorCode=None)
                    if item.get("state") != "received":
                        item["state"] = "accepted"
                    _write(review / DELIVERY_FILE, history)
                    return dict(item)
        except Exception as exc:
            state = "unconfirmed" if dispatched and not isinstance(exc, Rejected) else "failed"
            with store.locked(review):
                history = _deliveries(review)
                item = history["items"][key]
                if item.get("state") == "received":
                    return dict(item)
                item.update(state=state, errorCode=type(exc).__name__, failedAt=store.now_iso())
                _write(review / DELIVERY_FILE, history)
            raise


def _receipt_stage(item):
    """初改与复核各算一次接手。复核领取不改条目上的 claimedAt，不能用时间比较代替阶段。"""
    return "review" if isinstance(item, dict) and item.get("status") in ("review", "reviewing") else "draft"


def _receipt_key(seq, stage):
    if stage == "analysis":
        return "analysis:" + str(int(seq))
    if stage not in ("draft", "review"):
        raise ValueError("invalid-receipt-stage")
    return "handoff:" + str(int(seq)) + ":" + stage


def _claimed_analysis_rounds(review):
    import analysis_store

    claimed = []
    for aid in analysis_store._analyses_ids(Path(review)):
        for item in analysis_store.load(Path(review), aid)["rounds"]:
            if item.get("status") == "claimed":
                claimed.append({"analysis": aid, **item, "_event": "analysis"})
    return claimed


def _queued_analysis_rounds(review):
    import analysis_store

    return [{**item, "_event": "analysis"} for item in analysis_store.queue(Path(review))]


def _receipts(review):
    path = Path(review) / RECEIPT_FILE
    if not path.exists() and not path.is_symlink():
        return {"version": SCHEMA, "items": {}}
    value = _read(path)
    if not isinstance(value.get("items"), dict):
        raise ValueError("invalid-session-receipts")
    return value


def _receipt_time(value):
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
    except ValueError:
        return False


def _matches_receipt(item, binding, seq, stage):
    if not isinstance(item, dict) or item.get("bindingId") != binding["bindingId"]:
        return False
    if any(item.get(k) != v for k, v in binding_identity(binding).items()) or not _receipt_time(item.get("at")):
        return False
    # 旧回执只靠审阅内的绑定和阶段键定位。新回执另存三项，移错键或只剩部分字段时拒绝采信。
    if not {"reviewId", "seq", "stage"}.intersection(item):
        return True
    return (
        item.get("reviewId") == binding["reviewId"]
        and type(item.get("seq")) is int
        and item["seq"] == seq
        and item.get("stage") == stage
    )


def session_receipt(review, binding, seq, stage):
    """The bound session's takeover receipt for one batch stage or analysis round, or None."""
    if not binding or seq is None or stage not in ("draft", "review", "analysis"):
        return None
    try:
        item = _receipts(review)["items"].get(_receipt_key(seq, stage))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return item if _matches_receipt(item, binding, seq, stage) else None


def _matches_delivery(key, item, binding):
    """The delivery key and payload must refer to the same bound chat, event and batch."""
    if not isinstance(item, dict):
        return False
    event, seq = item.get("event"), item.get("seq")
    return (
        item.get("bindingId") == binding["bindingId"]
        and (
            ("reviewId" not in item and "threadId" not in item)
            or (item.get("reviewId") == binding["reviewId"] and item.get("threadId") == binding["threadId"])
        )
        and item.get("state") in ("connecting", "sending", "accepted", "received", "unconfirmed", "failed")
        and isinstance(event, str)
        and event in DELIVERY_EVENTS
        and type(seq) is int
        and seq > 0
        and key == _key(binding, event, seq)
        and item.get("cancelState") != "confirmed"
    )


def _delivery_evidence(item):
    if item.get("state") == "received" and not (
        isinstance(item.get("messageId"), str) and item["messageId"].strip() and _receipt_time(item.get("receivedAt"))
    ):
        return {**item, "state": "unconfirmed", "receivedAt": None}
    return item


def _delivery_item(review, binding, event, seq, *, deliveries=None):
    """Active (uncancelled) delivery record for this binding, event and seq, or None."""
    if not binding or seq is None:
        return None
    if deliveries is None:
        try:
            deliveries = _deliveries(review)["items"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
    key = _key(binding, event, seq)
    item = deliveries.get(key)
    return _delivery_evidence(item) if _matches_delivery(key, item, binding) else None


def _desktop_received(review, binding, event, seq, *, deliveries=None):
    item = _delivery_item(review, binding, event, seq, deliveries=deliveries)
    return isinstance(item, dict) and item.get("state") == "received"


def _delivery_state(review, binding, event, seq, *, deliveries=None):
    """Uncancelled delivery state for this binding and batch, or None when no active delivery exists."""
    item = _delivery_item(review, binding, event, seq, deliveries=deliveries)
    return item.get("state") if isinstance(item, dict) else None


def _latest_queued(items):
    queued = [batch for batch in items if batch.get("status") in ("pending", "review")]
    if not queued:
        return None
    return max(queued, key=lambda batch: int(batch.get("seq") or 0))


def _item_stage(item):
    if isinstance(item, dict) and (item.get("_event") == "analysis" or "analysis" in item):
        return "analysis"
    return _receipt_stage(item)


def _item_event(item):
    stage = _item_stage(item)
    if stage == "analysis":
        return "analysis"
    return "review" if stage == "review" else "handoff"


def takeover_receipt(review, binding, item, *, deliveries=None):
    """confirmed only after the bound session acknowledges the batch. A waiter claim is not a receipt."""
    if not binding or not isinstance(item, dict):
        return None
    stage = _item_stage(item)
    if binding.get("adapter") == "codex-desktop":
        event = _item_event(item)
        return (
            "confirmed"
            if _desktop_received(review, binding, event, item.get("seq"), deliveries=deliveries)
            else "unconfirmed"
        )
    return "confirmed" if session_receipt(review, binding, item.get("seq"), stage) else "unconfirmed"


def confirm_receipt(review, harness, session, seq=None):
    """Record that the bound wait session has the claimed batch or analysis round.

    A second confirm of the same stage by the same binding is idempotent. A draft receipt does not
    confirm a later review claim. Another session, a stopped review, and a batch that is not claimed
    are refused. The stored batch is left unchanged.
    """
    review = Path(review).resolve()
    import review_stop

    with store.locked(review):
        review_stop.assert_accepts_work(review)
        assert_claim_owner(review, harness, session)
        binding = load_binding(review)
        if not binding or binding.get("adapter") != "wait":
            raise ValueError("wait-adapter-required")
        items = store.handoff_load(review)["items"]
        active = [item for item in items if item.get("status") in ("claimed", "reviewing")]
        analysis_active = _claimed_analysis_rounds(review)
        all_active = active + analysis_active
        if seq is not None:
            matches = [candidate for candidate in all_active if int(candidate.get("seq", -1)) == int(seq)]
            if not matches:
                raise ValueError("nothing-to-confirm")
            if len(matches) > 1:
                raise ValueError("ambiguous-batches")
            item = matches[0]
        elif len(all_active) == 1:
            item = all_active[0]
        elif not all_active:
            raise ValueError("nothing-to-confirm")
        else:
            raise ValueError("ambiguous-batches")
        history = _receipts(review)
        stage = _item_stage(item)
        key = _receipt_key(item["seq"], stage)
        existing = history["items"].get(key)
        already = key in history["items"]
        if already and not _matches_receipt(existing, binding, item["seq"], stage):
            if isinstance(existing, dict) and existing.get("bindingId") != binding["bindingId"]:
                raise ValueError("receipt-other-binding")
            raise ValueError("invalid-session-receipt")
        if not already:
            who = binding_identity(binding)
            history["items"][key] = {
                "bindingId": binding["bindingId"],
                "reviewId": binding["reviewId"],
                "seq": item["seq"],
                "stage": stage,
                "at": store.now_iso(),
                "harness": who["harness"],
                "sessionId": who["sessionId"],
            }
            _write(review / RECEIPT_FILE, history)
        if stage == "analysis":
            clean = {k: v for k, v in item.items() if k != "_event"}
            return {"already": already, "event": "analysis", "item": {**clean, "stage": "analysis"}}
        return {
            "already": already,
            "item": {**item, "stage": stage, "userMessage": store.handoff_user_message(item)},
        }


def acknowledge(review, event, seq, message_id, thread):
    review = Path(review).resolve()
    import review_stop

    with store.locked(review):
        review_stop.assert_accepts_work(review)
        binding = load_binding(review)
        if not binding or binding.get("adapter") != "codex-desktop" or thread != binding["threadId"]:
            raise ValueError("acknowledgement-thread-mismatch")
        key = _key(binding, event, seq)
        history = _deliveries(review)
        item = history["items"].get(key)
        if (
            not _matches_delivery(key, item, binding)
            or not isinstance(message_id, str)
            or not message_id.strip()
            or item.get("messageId") != message_id
            or item.get("state") not in ("sending", "accepted", "received", "unconfirmed")
        ):
            raise ValueError("acknowledgement-delivery-mismatch")
        if item["state"] != "received" or not _receipt_time(item.get("receivedAt")):
            item["receivedAt"] = store.now_iso()
        item.update(state="received", errorCode=None)
        _write(review / DELIVERY_FILE, history)
        return dict(item)


def _latest_by_event(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按事件类型分别取最新（类型内 seq 最大的一条）；未登记的类型不参与统计，也不抢汇总。"""
    latest: dict[str, dict[str, Any]] = {}
    for v in items:
        event = v.get("event")
        if event in DELIVERY_EVENTS and (event not in latest or v.get("seq", 0) > latest[event].get("seq", 0)):
            latest[event] = v
    return {name: latest[name] for name in DELIVERY_EVENTS if name in latest}


# 状态输出里跟随投递记录走的字段：汇总条目与 events 分项共用（分项另加 state，事件名就是它的键）
STATUS_FIELDS = ("seq", "messageId", "acceptedAt", "receivedAt", "errorCode", "turnId")


def status(review, *, binding=_ANY_BINDING, handoff=None, manifest=None, waiting=None):
    review = Path(review).resolve()
    binding = store.pre_read(binding, _ANY_BINDING, lambda: load_binding(review, manifest=manifest))
    if not binding:
        return {
            "adapter": None,
            "state": "unconfigured",
            "receiver": receiver_status(review, binding=binding, handoff=handoff, waiting=waiting),
        }
    if binding["adapter"] == "wait":
        return {
            "adapter": "wait",
            "state": "bound",
            "receiver": receiver_status(review, binding=binding, handoff=handoff, waiting=waiting),
        }
    items = [
        _delivery_evidence(item)
        for key, item in _deliveries(review)["items"].items()
        if _matches_delivery(key, item, binding)
    ]
    by_event = _latest_by_event(items)
    # 汇总条目从各类型的最新里挑：seq 最大、相同时登记顺序靠后的优先（与只登记两类时的旧口径一致）
    latest = max(
        by_event.values(), key=lambda v: (v.get("seq", 0), list(DELIVERY_EVENTS).index(v.get("event"))), default={}
    )
    return {
        "adapter": binding["adapter"],
        "state": latest.get("state", "bound"),
        "receiver": receiver_status(review, binding=binding, handoff=handoff, waiting=waiting),
        **{k: latest[k] for k in ("seq", "event", *STATUS_FIELDS) if k in latest},
        "events": {event: {k: v[k] for k in ("state", *STATUS_FIELDS) if k in v} for event, v in by_event.items()},
    }


def public_status(review, *, binding=_ANY_BINDING, handoff=None, manifest=None, waiting=None):
    """binding / handoff / waiting / manifest：调用方已读好的接收方绑定、批次记录、监听状态（waiting_state）
    与绑定校验用的 review.json（一次请求里只读一次时传入，见 serve.py 的请求快照）；
    都不传就自己读，读取失败时的降级结果与原来一致。"""
    try:
        return status(review, binding=binding, handoff=handoff, manifest=manifest, waiting=waiting)
    except (OSError, ValueError, KeyError):
        return {"adapter": "codex-desktop", "state": "error", "errorCode": "invalid-binding-or-receipt"}


def waiting_state(review, binding) -> str:
    """这个绑定的监听状态（listener.py 的 alive / unresponsive / stale / exited / missing）。

    存活判断只有 listener.listener_state 一处：监听锁的持有者，或私有、文件名、归属、身份与有效期都对得上
    且进程还活着的等待标记。页面按 scope="any" 算：只等批次或只等某一阶段的认领等待也会接收提交，算「等待中」；
    ensure-wait 只认接收全部提交的监听者。listener 依赖本模块，这里按需导入，避免循环导入。
    """
    import listener

    return listener.listener_state(review, binding, scope="any")[0]


# 接手未确认或接收不可用时附带的监听细节：只报异常退出、标记过期与无响应，正常缺失不另加说明
LISTENER_DETAILS = ("exited", "stale", "unresponsive")


def receiver_status(review, active_binding=_ANY_BINDING, *, binding=_ANY_BINDING, handoff=None, waiting=None):
    """Public receiver metadata. Never return paths, socket addresses or hook commands.

    binding / handoff / waiting：调用方已读好的接收方绑定、批次记录与监听状态（waiting_state；旧调用方传布尔值也认）
    （一次请求里只读一次时传入，见 serve.py 的请求快照）；都不传就自己读，读取失败时的降级结果与原来一致。
    waiting 为 None 表示这次调用还没读过等待标记。未确认的认领会自己读一次，用来附上监听细节；
    已确认正在处理、没有绑定、以及桌面事件绑定都不会把 None 当成「没在等待」。
    等待型绑定没有存活监听、也没有已确认的处理中批次时，状态是 unavailable，不是 idle。
    """
    try:
        binding = store.pre_read(binding, _ANY_BINDING, lambda: load_binding(review))
        if not binding:
            return {
                "state": "restart-required" if active_binding is not _ANY_BINDING and active_binding else "unconfigured"
            }
        result = {"bindingId": binding["bindingId"], "adapter": binding["adapter"], **binding_identity(binding)}
        if active_binding is not _ANY_BINDING and (active_binding or {}).get("bindingId") != binding["bindingId"]:
            return {**result, "state": "restart-required"}
        items = store.pre_read(handoff, None, lambda: store.handoff_load(Path(review)))["items"]
        deliveries = None
        if binding["adapter"] == "codex-desktop":
            try:
                deliveries = _deliveries(review)["items"]
            except (OSError, ValueError, KeyError, TypeError):
                deliveries = {}
        active = [b for b in items if b.get("status") in ("claimed", "reviewing")] + _claimed_analysis_rounds(review)
        if active:
            # A claim, a live process, or an accepted delivery is not the session taking the batch.
            # Never hide an unconfirmed claimed item behind another confirmed item.
            evaluated = [(b, takeover_receipt(review, binding, b, deliveries=deliveries)) for b in active]
            unconfirmed = [b for b, r in evaluated if r != "confirmed"]
            if unconfirmed:
                if binding["adapter"] == "codex-desktop":
                    with_state = [
                        (b, _delivery_state(review, binding, _item_event(b), b.get("seq"), deliveries=deliveries))
                        for b in unconfirmed
                    ]
                    failed = [b for b, st in with_state if st == "failed"]
                    if failed:
                        item = max(failed, key=lambda batch: int(batch.get("seq") or 0))
                        return {
                            **result,
                            "state": "unavailable",
                            "receipt": "unconfirmed",
                            "seq": item.get("seq"),
                            "recovery": "event-bind",
                        }
                    item = max(unconfirmed, key=lambda batch: int(batch.get("seq") or 0))
                    return {
                        **result,
                        "state": "unconfirmed",
                        "receipt": "unconfirmed",
                        "seq": item.get("seq"),
                        "recovery": "event-ack",
                    }
                item = max(unconfirmed, key=lambda batch: int(batch.get("seq") or 0))
                reported = {
                    **result,
                    "state": "unconfirmed",
                    "receipt": "unconfirmed",
                    "seq": item.get("seq"),
                    "recovery": "confirm",
                }
                listening = store.pre_read(waiting, None, lambda: waiting_state(review, binding))
                if listening in LISTENER_DETAILS:
                    reported["listener"] = listening
                return reported
            item = max(active, key=lambda batch: int(batch.get("seq") or 0))
            return {
                **result,
                "state": "processing",
                "receipt": "confirmed",
                "seq": item.get("seq"),
            }
        if binding["adapter"] == "codex-desktop":
            queued_all = [b for b in items if b.get("status") in ("pending", "review")] + _queued_analysis_rounds(
                review
            )
            if queued_all:
                with_state = [
                    (b, _delivery_state(review, binding, _item_event(b), b.get("seq"), deliveries=deliveries))
                    for b in queued_all
                ]
                failed = [b for b, st in with_state if st == "failed"]
                if failed:
                    chosen = max(failed, key=lambda batch: int(batch.get("seq") or 0))
                    return {
                        **result,
                        "state": "unavailable",
                        "receipt": "unconfirmed",
                        "seq": chosen.get("seq"),
                        "recovery": "event-bind",
                    }
                pending_ack = [b for b, st in with_state if st in ("sending", "accepted", "unconfirmed")]
                if pending_ack:
                    chosen = max(pending_ack, key=lambda batch: int(batch.get("seq") or 0))
                    return {
                        **result,
                        "state": "unconfirmed",
                        "receipt": "unconfirmed",
                        "seq": chosen.get("seq"),
                        "recovery": "event-ack",
                    }
            return {**result, "state": "event"}
        listening = store.pre_read(waiting, None, lambda: waiting_state(review, binding))
        if listening is True or listening == "alive":  # 旧调用方仍可能传布尔值
            return {**result, "state": "waiting"}
        reported = {**result, "state": "unavailable", "recovery": "ensure-wait"}
        queued = _latest_queued(items)
        if queued is None:
            queued_rounds = _queued_analysis_rounds(review)
            if queued_rounds:
                queued = max(queued_rounds, key=lambda batch: int(batch.get("seq") or 0))
        if queued:
            reported["seq"] = queued.get("seq")
        if listening in LISTENER_DETAILS:
            reported["listener"] = listening
        return reported
    except (OSError, ValueError, KeyError, TypeError):
        return {"state": "error"}


def hook_command(review, custom=None, *, binding=_ANY_BINDING):
    if binding is _ANY_BINDING:
        binding = load_binding(review)
    if binding and custom:
        raise ValueError("saved-agent-binding-conflicts-with-custom-hook")
    return (
        [sys.executable, str(Path(__file__).resolve()), "deliver", str(Path(review).resolve())]
        if binding and binding["adapter"] == "codex-desktop"
        else custom
    )


def assert_claim_owner(
    review, harness=None, session=None, *, expected_binding=_ANY_BINDING, binding=_ANY_BINDING, manifest=None
):
    """binding / manifest：调用方已读好的接收方绑定与绑定校验用的 review.json
    （一次请求里只读一次时传入，见 serve.py 的请求快照）；都不传就自己读，降级结果与原来一致。"""
    binding = store.pre_read(binding, _ANY_BINDING, lambda: load_binding(review, manifest=manifest))
    if (
        not binding
        and (manifest if manifest is not None else ledger.read_manifest(review)).get("format", {}).get("report")
        == "video"
    ):
        raise ValueError("video-receiver-required: bind this review to a receiver session before claiming")
    if expected_binding is not _ANY_BINDING and (binding or {}).get("bindingId") != expected_binding:
        raise ValueError("agent-binding-changed: restart the waiter in the bound session")
    if binding and caller_identity(harness, session) != binding_identity(binding):
        raise ValueError("review-bound-to-another-session: use the bound session or explicitly transfer")


def _active_deliveries(review):
    """Include accepted work from older bindings even when it has lost its route."""
    deliveries = []
    queues = {}
    for key, item in _deliveries(review)["items"].items():
        # Callers hold the dispatch lock. A leftover connecting record never sent a start-turn.
        if item.get("state") not in ("sending", "accepted", "received", "unconfirmed"):
            continue
        event, seq = item.get("event"), item.get("seq")
        if event not in DELIVERY_EVENTS:
            continue
        if event not in queues:
            entry = DELIVERY_EVENTS[event]
            finder = entry.get("items")
            candidates = finder(review) if finder else store.handoff_load(review)["items"]
            active_statuses = {entry["awaiting"], "claimed", "reviewing"}
            if event == "analysis":
                # Voiding a submitted round in the analysis log does not stop its desktop turn.
                active_statuses.add("void")
            queues[event] = {
                candidate.get("seq") for candidate in candidates if candidate.get("status") in active_statuses
            }
        if seq in queues[event]:
            deliveries.append({**item, "key": key})
    return deliveries


def active_work(review):
    """Work that still needs an explicit cancellation confirmation before stopping."""
    review = Path(review).resolve()
    return {
        "batches": [
            item for item in store.handoff_load(review)["items"] if item.get("status") in ("claimed", "reviewing")
        ],
        "analyses": [item for item in analysis_store.delivery_items(review) if item.get("status") == "claimed"],
        "deliveries": _active_deliveries(review),
    }


def _cancel_confirmed(reply, turn_id):
    result = reply.get("result", {})
    payload = result.get("result", result) if isinstance(result, dict) else {}
    turn = payload.get("turn", {}) if isinstance(payload, dict) else {}
    return (
        isinstance(turn, dict)
        and turn.get("id") == turn_id
        and turn.get("status") in ("cancelled", "canceled", "interrupted", "completed")
    )


def cancel_review(review, *, deadline):
    review = Path(review).resolve()
    active = active_work(review)
    if not any(active.values()):
        return {"state": "stopped", "confirmed": True}
    binding = load_binding(review)
    deliveries = active["deliveries"]
    binding_id = (binding or {}).get("bindingId")
    covered = {(item.get("event"), item.get("seq")) for item in deliveries if item.get("bindingId") == binding_id}
    untracked = [
        ("review" if item.get("status") == "reviewing" else "handoff", item.get("seq"))
        for item in active["batches"]
        if ("review" if item.get("status") == "reviewing" else "handoff", item.get("seq")) not in covered
    ] + [("analysis", item.get("seq")) for item in active["analyses"] if ("analysis", item.get("seq")) not in covered]
    if (not binding or binding["adapter"] != "codex-desktop") and (
        untracked or any(item.get("cancelState") != "confirmed" for item in deliveries)
    ):
        return {
            "state": "incomplete",
            "error": "agent-cancellation-unsupported",
            "capabilityGap": "confirmed-review-scoped-cancellation",
            "active": {name: len(items) for name, items in active.items()},
        }
    failures, confirmed = [], []
    for item in deliveries:
        key, turn_id = item["key"], item.get("turnId")
        if item.get("cancelState") == "confirmed":
            confirmed.append(turn_id)
            continue
        if item.get("bindingId") != binding_id:
            failures.append({"event": item.get("event"), "seq": item.get("seq"), "code": "agent-binding-unavailable"})
            continue
        if not turn_id:
            code = "agent-delivery-in-flight" if item.get("state") == "sending" else "agent-turn-id-unavailable"
            failures.append({"event": item.get("event"), "seq": item.get("seq"), "code": code})
            continue
        try:
            _record(
                review,
                key,
                {
                    "cancelState": "cancelling",
                    "cancelRequestedAt": store.now_iso(),
                    "cancelReviewId": binding["reviewId"],
                    "cancelBindingId": binding["bindingId"],
                    "cancelError": None,
                },
                deadline=deadline,
            )
            remaining = max(0.0, deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError("agent-cancel-timeout")
            with contextlib.closing(DesktopIPC(binding["socketPath"], timeout=remaining, deadline=deadline)) as ipc:
                owner = ipc.owner(binding["threadId"])
                reply = ipc.cancel(binding, owner, turn_id)
            if not _cancel_confirmed(reply, turn_id):
                raise ValueError("agent-cancel-confirmation-required")
            _record(
                review,
                key,
                {"cancelState": "confirmed", "cancelConfirmedAt": store.now_iso(), "cancelError": None},
                deadline=deadline,
            )
            confirmed.append(turn_id)
        except Exception as error:
            if isinstance(error, BlockingIOError):
                code = "agent-record-timeout"
            else:
                code = (
                    "agent-cancel-rejected"
                    if isinstance(error, Rejected)
                    else "agent-cancel-timeout"
                    if isinstance(error, (TimeoutError, socket.timeout))
                    else str(error)
                    if str(error).startswith("agent-cancel-")
                    else "agent-cancel-unconfirmed"
                )
                try:
                    _record(
                        review,
                        key,
                        {"cancelState": "unconfirmed", "cancelError": code, "cancelFailedAt": store.now_iso()},
                        deadline=deadline,
                    )
                except BlockingIOError:
                    code = "agent-record-timeout"
            failures.append({"event": item.get("event"), "seq": item.get("seq"), "code": code})
    if failures or untracked:
        return {
            "state": "incomplete",
            "error": "agent-work-untracked" if untracked and not failures else "agent-cancel-unconfirmed",
            "capabilityGap": "confirmed-review-scoped-cancellation",
            "failures": failures,
            "untracked": untracked,
            "confirmedTurns": confirmed,
        }
    return {"state": "stopped", "confirmed": True, "confirmedTurns": confirmed}


def main(argv=None):
    fsutil.configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("bind", "check", "status", "ack", "deliver", "unbind"):
        p = sub.add_parser(command)
        p.add_argument("review")
        if command == "bind":
            p.add_argument("--adapter", choices=("codex-desktop", "wait"), default="codex-desktop")
            p.add_argument("--harness", default=os.environ.get("AE_HARNESS"))
            p.add_argument("--session", default=os.environ.get("AE_SESSION_ID"))
            p.add_argument("--thread", default=os.environ.get("CODEX_THREAD_ID"))
            p.add_argument("--socket", type=Path)
            p.add_argument("--replace", action="store_true")
        if command == "ack":
            p.add_argument("--seq", type=int, required=True)
            p.add_argument("--event", choices=list(DELIVERY_EVENTS), required=True)
            p.add_argument("--message-id", required=True)
    args = parser.parse_args(argv)
    import vault_reviews

    review = vault_reviews.resolve_dir(args.review)
    with vault_reviews.operation(review):
        if args.command == "bind":
            if args.adapter == "wait":
                result = bind_wait(review, args.harness, args.session, args.replace)
                result = {"state": "bound", **binding_identity(result), "restartRequired": True}
            else:
                if not args.thread:
                    raise ValueError("thread-required: use --thread or CODEX_THREAD_ID")
                result = bind(review, args.thread, args.socket, args.replace)
                result = {"state": "bound", "threadId": result["threadId"], "restartRequired": True}
        elif args.command == "check":
            binding = load_binding(review)
            if not binding:
                raise ValueError("no-agent-binding")
            if binding["adapter"] == "wait":
                result = {"adapter": "wait", "receiver": receiver_status(review), "chatReceiptVerified": False}
            else:
                with contextlib.closing(DesktopIPC(binding["socketPath"])) as ipc:
                    result = {"ownerFound": bool(ipc.owner(binding["threadId"])), "chatReceiptVerified": False}
        elif args.command == "ack":
            result = acknowledge(review, args.event, args.seq, args.message_id, os.environ.get("CODEX_THREAD_ID"))
        elif args.command == "deliver":
            payload = json.load(sys.stdin)
            binding = load_binding(review)
            if (
                not binding
                or binding["adapter"] != "codex-desktop"
                or payload.get("bindingId") != binding["bindingId"]
                or payload.get("app") != "annotation-everything"
                or payload.get("reviewId") != binding["reviewId"]
                or Path(payload.get("reviewDir", "")).resolve() != review.resolve()
            ):
                raise ValueError("delivery-event-identity-mismatch")
            result = deliver(
                review, payload.get("event"), payload.get("seq"), expected_binding=payload.get("bindingId")
            )
        elif args.command == "unbind":
            with dispatch_lock(review), store.locked(review):
                assert_transferable(review)
                if (review / BINDING_FILE).exists() or (review / BINDING_FILE).is_symlink():
                    _read(review / BINDING_FILE)
                (review / BINDING_FILE).unlink(missing_ok=True)
            result = {"state": "unconfigured", "restartRequired": True}
        else:
            result = status(review)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import vault

    try:
        sys.exit(main())
    except vault.VaultError as error:
        print(f"{error.code}: {error.message()}", file=sys.stderr)
        sys.exit(2)
    except (ledger.LedgerError, OSError, ValueError, KeyError, RuntimeError) as error:
        print("annotation-everything delivery: " + str(error), file=sys.stderr)
        sys.exit(2)
