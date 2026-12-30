"""Session takeover is a receipt, not a waiter claim. Synthetic reviews only."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill/annotation-everything/scripts"
sys.path.insert(0, str(SCRIPTS))
os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")

import analysis_store  # noqa: E402
import listener  # noqa: E402
import notes_store as store  # noqa: E402
import review_overview  # noqa: E402
import review_stop  # noqa: E402
import serve  # noqa: E402
import wakeup  # noqa: E402

HARNESS, SESSION = "Claude Code", "session-a"
CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ("AE_HARNESS", "AE_SESSION_ID", "CODEX_THREAD_ID")}


class SessionReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-receipt-")
        self.addCleanup(self.temp.cleanup)
        self.review = Path(self.temp.name) / "review"
        self.review.mkdir()
        (self.review / "review.json").write_text(json.dumps({"reviewId": "3" * 16}), encoding="utf-8")
        self.binding = wakeup.bind_wait(self.review, HARNESS, SESSION)

    def notes(self, *args):
        run = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                *args,
                str(self.review),
                "--harness",
                HARNESS,
                "--session",
                SESSION,
            ],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
            timeout=30,
        )
        return run

    def claim_once(self, message="Synthetic batch"):
        store.handoff_submit(self.review, message)
        waited = self.notes("wait", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(waited.returncode, 0, waited.stdout + waited.stderr)
        return waited

    def claims(self):
        log = self.review / store.LOG_FILE
        if not log.exists():
            return 0
        return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if '"op": "handoff-claim"' in line)

    def batch(self):
        return store.handoff_load(self.review)["items"][-1]

    def test_waiter_claim_without_a_session_is_unconfirmed(self):
        self.claim_once()
        item = self.batch()
        self.assertEqual(item["status"], "claimed")
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual(receiver["state"], "unconfirmed")
        self.assertEqual(receiver["receipt"], "unconfirmed")
        self.assertNotEqual(receiver["state"], "processing")
        self.assertIsNone(serve.review_row("3" * 16, {"dir": str(self.review), "port": None})["receiptConfirmed"])
        self.assertFalse((self.review / wakeup.DELIVERY_FILE).exists())

    def test_bound_session_confirms_without_claiming_again(self):
        self.claim_once("Synthetic continuation")
        before = self.batch()
        claim_count = self.claims()
        confirmed = self.notes("confirm")
        self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
        self.assertIn("Synthetic continuation", confirmed.stdout)
        after = self.batch()
        self.assertEqual(after["status"], "claimed")
        self.assertEqual(after["claimedAt"], before["claimedAt"])
        self.assertEqual(self.claims(), claim_count)
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual((receiver["state"], receiver["receipt"], receiver["seq"]), ("processing", "confirmed", 1))
        row = serve.review_row("3" * 16, {"dir": str(self.review), "port": None})
        self.assertTrue(row["receiptConfirmed"])
        again = self.notes("confirm")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(self.batch()["claimedAt"], before["claimedAt"])
        self.assertEqual(self.claims(), claim_count)
        self.assertFalse((self.review / wakeup.DELIVERY_FILE).exists())

    def test_another_session_cannot_confirm(self):
        self.claim_once()
        other = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                "confirm",
                str(self.review),
                "--harness",
                "Codex",
                "--session",
                "session-b",
            ],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
            timeout=30,
        )
        self.assertEqual(other.returncode, 2, other.stdout + other.stderr)
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "unconfirmed")

    def test_stopped_review_cannot_confirm(self):
        self.claim_once()
        review_stop.begin(self.review)
        stopped = self.notes("confirm")
        self.assertEqual(stopped.returncode, 4, stopped.stdout + stopped.stderr)
        self.assertEqual(self.batch()["status"], "claimed")
        self.assertEqual(wakeup.receiver_status(self.review)["receipt"], "unconfirmed")

    def test_confirm_without_a_claimed_batch_exits_3(self):
        empty = self.notes("confirm")
        self.assertEqual(empty.returncode, 3, empty.stdout + empty.stderr)

    def test_wait_binding_without_a_listener_is_unavailable(self):
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual((receiver["state"], receiver["recovery"]), ("unavailable", "ensure-wait"))
        self.assertNotIn("listener", receiver)
        self.assertNotIn("socketPath", receiver)
        self.assertNotIn(str(self.review), json.dumps(receiver))

    def test_overview_command_is_confirm_while_takeover_is_unconfirmed(self):
        self.claim_once()
        status = wakeup.public_status(self.review)
        self.assertEqual(status["receiver"]["recovery"], "confirm")
        self.assertEqual(
            review_overview.wait_command("3" * 16, hook=False, receiver=status),
            "notes.py confirm 33333333",
        )

    def test_desktop_connection_refused_keeps_the_submission_unavailable(self):
        binding = self.write_desktop_binding()
        store.handoff_submit(self.review, "Synthetic refused")
        self.record_delivery(binding, "failed", errorCode="ConnectionRefusedError")
        self.assertEqual(self.batch()["status"], "pending")
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual((receiver["state"], receiver["recovery"], receiver["seq"]), ("unavailable", "event-bind", 1))
        self.assertNotEqual(receiver["state"], "processing")
        encoded = json.dumps(receiver)
        self.assertNotIn("socketPath", encoded)
        self.assertNotIn(str(self.review), encoded)
        row = serve.review_row("3" * 16, {"dir": str(self.review), "port": None})
        self.assertIsNone(row["receiptConfirmed"])
        self.assertEqual(row["pending"], 1)
        self.assertFalse(row["processing"])

    def test_accepted_desktop_delivery_is_unconfirmed_until_the_chat_acks(self):
        binding = self.write_desktop_binding()
        store.handoff_submit(self.review, "Synthetic accepted")
        self.record_delivery(binding, "accepted", messageId="msg-1")
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual(
            (receiver["state"], receiver["receipt"], receiver["recovery"]), ("unconfirmed", "unconfirmed", "event-ack")
        )
        self.assertEqual(self.batch()["status"], "pending")
        row = serve.review_row("3" * 16, {"dir": str(self.review), "port": None})
        self.assertIsNone(row["receiptConfirmed"])
        wakeup.acknowledge(self.review, "handoff", 1, "msg-1", binding["threadId"])
        self.assertEqual(self.batch()["status"], "pending")
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "event")
        self.assertNotEqual(wakeup.receiver_status(self.review)["state"], "processing")
        store.handoff_claim(self.review, by="Synthetic")
        taken = wakeup.receiver_status(self.review)
        self.assertEqual((taken["state"], taken["receipt"]), ("processing", "confirmed"))
        self.assertTrue(serve.review_row("3" * 16, {"dir": str(self.review), "port": None})["receiptConfirmed"])

    def test_duplicate_dispatch_checks_the_recorded_ack_without_replaying(self):
        binding = self.write_desktop_binding()
        store.handoff_submit(self.review, "Synthetic retry")
        self.record_delivery(
            binding, "accepted", messageId="msg-1", reviewId=binding["reviewId"], threadId=binding["threadId"]
        )
        wakeup.acknowledge(self.review, "handoff", 1, "msg-1", binding["threadId"])
        self.assertEqual(wakeup.deliver(self.review, "handoff", 1)["state"], "received")
        self.record_delivery(binding, "received", receivedAt=None)
        path = self.review / wakeup.DELIVERY_FILE
        damaged = path.read_bytes()
        self.assertEqual(wakeup.deliver(self.review, "handoff", 1)["state"], "unconfirmed")
        self.assertEqual(path.read_bytes(), damaged)
        self.record_delivery(binding, "received", reviewId="4" * 16)
        mismatched = path.read_bytes()
        with self.assertRaises(ValueError):
            wakeup.deliver(self.review, "handoff", 1)
        self.assertEqual(path.read_bytes(), mismatched)
        self.assertEqual(self.batch()["status"], "pending")

    def test_desktop_receipt_requires_the_matching_delivery_and_chat_ack(self):
        binding = self.write_desktop_binding()
        store.handoff_submit(self.review, "Synthetic desktop proof")
        self.record_delivery(binding, "accepted", messageId="msg-1")
        store.handoff_claim(self.review, by="Synthetic")
        wakeup.acknowledge(self.review, "handoff", 1, "msg-1", binding["threadId"])
        path = self.review / wakeup.DELIVERY_FILE
        history = json.loads(path.read_text(encoding="utf-8"))
        key, current = next(iter(history["items"].items()))
        for name, target, changes in (
            ("stage", f"{binding['bindingId']}:review:1", {}),
            ("review", key, {"reviewId": "4" * 16}),
            ("missing chat", key, {"reviewId": binding["reviewId"]}),
            ("missing review", key, {"threadId": binding["threadId"]}),
            ("invalid state", key, {"state": "processing"}),
            ("chat", key, {"threadId": "22222222-2222-4222-8222-222222222223"}),
            ("batch", key, {"seq": 2}),
            ("event", key, {"event": "review"}),
            ("cancelled", key, {"cancelState": "confirmed"}),
            ("missing message", key, {"messageId": None}),
            ("missing ack", key, {"receivedAt": None}),
            ("invalid ack", key, {"receivedAt": "not a timestamp"}),
        ):
            with self.subTest(name=name):
                stale = {**history, "items": {target: {**current, **changes}}}
                path.write_text(json.dumps(stale), encoding="utf-8")
                status = wakeup.public_status(self.review)
                self.assertEqual(status["receiver"]["state"], "unconfirmed")
                self.assertNotIn(status["state"], ("received", "processing"))
                if name in ("missing ack", "invalid ack"):
                    # Only a fresh acknowledgement from the original chat recovers this exact message.
                    wakeup.acknowledge(self.review, "handoff", 1, "msg-1", binding["threadId"])
                    self.assertEqual(wakeup.receiver_status(self.review)["state"], "processing")
                    continue
                with self.assertRaises(ValueError):
                    wakeup.acknowledge(self.review, "handoff", 1, "msg-1", binding["threadId"])
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), stale)
        self.assertEqual(self.claims(), 1)

    def test_desktop_claim_without_ack_is_not_processing(self):
        binding = self.write_desktop_binding()
        store.handoff_submit(self.review, "Synthetic claimed early")
        self.record_delivery(binding, "accepted", messageId="msg-2")
        store.handoff_claim(self.review, by="Synthetic")
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual((receiver["state"], receiver["recovery"]), ("unconfirmed", "event-ack"))
        self.assertIsNone(serve.review_row("3" * 16, {"dir": str(self.review), "port": None})["receiptConfirmed"])

    def test_confirm_json_names_the_same_batch_and_a_second_confirm_is_already(self):
        self.claim_once("Synthetic json")
        first = self.notes("confirm", "--json")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        body = json.loads(first.stdout)
        self.assertEqual(
            body,
            {
                "confirmed": True,
                "already": False,
                "replayed": False,
                "seq": 1,
                "status": "claimed",
                "stage": "draft",
                "receipt": "confirmed",
            },
        )
        again = self.notes("confirm", "--json")
        self.assertTrue(json.loads(again.stdout)["already"])
        self.assertEqual(self.claims(), 1)

    def test_confirm_seq_selects_one_batch_and_rejects_a_foreign_receipt(self):
        self.claim_once()
        missing = self.notes("confirm", "--seq", "9")
        self.assertEqual(missing.returncode, 3, missing.stdout + missing.stderr)
        wakeup._write(
            self.review / wakeup.RECEIPT_FILE,
            {
                "version": wakeup.SCHEMA,
                "items": {
                    "handoff:1:draft": {
                        "bindingId": "99999999-9999-4999-8999-999999999999",
                        "at": "2026-01-01T00:00:00Z",
                        "harness": "Codex",
                        "sessionId": "other",
                    }
                },
            },
        )
        refused = self.notes("confirm", "--seq", "1")
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "unconfirmed")
        self.assertEqual(self.claims(), 1)

    def test_misplaced_or_incomplete_receipt_is_not_proof_of_takeover(self):
        self.claim_once("Synthetic receipt check")
        recorded = self.notes("confirm", "--json")
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        path = self.review / wakeup.RECEIPT_FILE
        history = json.loads(path.read_text(encoding="utf-8"))
        current = history["items"]["handoff:1:draft"]
        self.assertEqual((current["reviewId"], current["seq"], current["stage"]), ("3" * 16, 1, "draft"))
        before = self.batch()
        for field, value in (
            ("reviewId", "4" * 16),
            ("seq", 2),
            ("stage", "review"),
            ("sessionId", "session-b"),
            ("harness", "Codex"),
            ("at", None),
        ):
            with self.subTest(field=field):
                invalid = {**current, field: value}
                history["items"]["handoff:1:draft"] = invalid
                path.write_text(json.dumps(history), encoding="utf-8")
                receiver = wakeup.public_status(self.review, waiting="alive")["receiver"]
                self.assertEqual((receiver["state"], receiver["receipt"]), ("unconfirmed", "unconfirmed"))
                self.assertIsNone(
                    serve.review_row("3" * 16, {"dir": str(self.review), "port": None})["receiptConfirmed"]
                )
                refused = self.notes("confirm", "--seq", "1", "--json")
                self.assertEqual(refused.returncode, 2, refused.stdout)
                self.assertIn("confirm", refused.stderr)
                self.assertNotIn(str(self.review), refused.stderr)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), history)
                self.assertEqual(self.batch(), before)

        # A valid receipt written before the optional review and stage fields remains usable.
        legacy = {name: current[name] for name in ("bindingId", "sessionId", "harness", "at")}
        for item in (legacy, current):
            history["items"]["handoff:1:draft"] = item
            path.write_text(json.dumps(history), encoding="utf-8")
            self.assertEqual(wakeup.receiver_status(self.review)["state"], "processing")
            again = self.notes("confirm", "--json")
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertTrue(json.loads(again.stdout)["already"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), history)
        self.assertEqual(self.claims(), 1)

    def test_ambiguous_confirm_exits_5_until_seq_is_named(self):
        self.claim_once("Synthetic first")
        doc = store.handoff_load(self.review)
        extra = {**doc["items"][0], "seq": 2, "status": "claimed", "message": "Synthetic second"}
        doc["items"].append(extra)
        doc["seq"] = 2
        (self.review / store.HANDOFF_FILE).write_text(json.dumps(doc), encoding="utf-8")
        ambiguous = self.notes("confirm")
        self.assertEqual(ambiguous.returncode, 5, ambiguous.stdout + ambiguous.stderr)
        named = self.notes("confirm", "--seq", "2")
        self.assertEqual(named.returncode, 0, named.stdout + named.stderr)
        self.assertIn("Synthetic second", named.stdout)
        self.assertEqual(self.claims(), 1)
        self.assertIsNone(wakeup.session_receipt(self.review, self.binding, 1, "draft"))
        self.assertIsNotNone(wakeup.session_receipt(self.review, self.binding, 2, "draft"))

    def test_three_batches_keep_order_and_stop_at_the_requested_review(self):
        store.handoff_submit(self.review, "Batch one", target="review")
        first = self.notes("wait", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        store.handoff_submit(self.review, "Batch two")
        blocked = self.notes("wait", "--timeout", "0.4", "--interval", "0.1")
        self.assertEqual(blocked.returncode, 3, blocked.stdout + blocked.stderr)
        self.assertEqual(self.statuses(), ["claimed", "pending"])
        self.assertEqual(self.notes("confirm").returncode, 0)
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "processing")
        drafted = self.notes("done", "--seq", "1", "--summary", "stopped for review")
        self.assertEqual(drafted.returncode, 0, drafted.stdout + drafted.stderr)
        self.assertEqual(self.statuses(), ["drafted", "pending"])
        forbidden = self.notes("done", "--seq", "1", "--final")
        self.assertNotEqual(forbidden.returncode, 0)
        self.assertEqual(self.status_of(1), "drafted")
        second = self.notes("wait", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("Batch two", second.stdout)
        store.handoff_submit(self.review, "Batch three")
        self.assertEqual(self.statuses(), ["drafted", "claimed", "pending"])
        still_busy = self.notes("wait", "--timeout", "0.4", "--interval", "0.1")
        self.assertEqual(still_busy.returncode, 3, still_busy.stdout + still_busy.stderr)
        self.assertEqual(self.status_of(3), "pending")
        self.assertEqual(self.notes("confirm").returncode, 0)
        self.assertEqual(self.notes("done", "--seq", "2", "--summary", "two").returncode, 0)
        third = self.notes("wait", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
        self.assertIn("Batch three", third.stdout)
        self.assertEqual(self.claims(), 3)
        store.handoff_request_review(self.review, 1, "please check")
        self.assertEqual(self.status_of(1), "review")
        still = self.notes("wait", "--timeout", "0.4", "--interval", "0.1")
        self.assertEqual(still.returncode, 3, still.stdout + still.stderr)
        self.assertEqual(self.status_of(1), "review")
        self.assertEqual(self.status_of(3), "claimed")
        self.assertEqual(self.notes("confirm").returncode, 0)
        self.assertEqual(self.notes("done", "--seq", "3", "--summary", "three").returncode, 0)
        review = self.notes("wait", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(review.returncode, 0, review.stdout + review.stderr)
        self.assertEqual(self.status_of(1), "reviewing")
        confirmed = self.notes("confirm")
        self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
        self.assertIn("please check", confirmed.stdout)
        self.assertEqual(self.status_of(1), "reviewing")
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "processing")
        self.assertEqual(self.claims(), 4)

    def test_review_claim_stays_unconfirmed_until_its_own_receipt(self):
        store.handoff_submit(self.review, "Synthetic draft", target="review")
        claimed = self.notes("wait", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)
        draft = self.notes("confirm", "--json")
        self.assertEqual(draft.returncode, 0, draft.stdout + draft.stderr)
        self.assertFalse(json.loads(draft.stdout)["already"])
        self.assertEqual(self.notes("done", "--seq", "1", "--summary", "stopped for review").returncode, 0)
        store.handoff_request_review(self.review, 1, "please check the review stage")
        reviewing = self.notes("wait", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(reviewing.returncode, 0, reviewing.stdout + reviewing.stderr)
        self.assertEqual(self.status_of(1), "reviewing")
        gap = wakeup.receiver_status(self.review)
        self.assertEqual(
            (gap["state"], gap["receipt"], gap.get("recovery"), gap["seq"]),
            ("unconfirmed", "unconfirmed", "confirm", 1),
        )
        again = self.notes("confirm", "--json")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        body = json.loads(again.stdout)
        self.assertFalse(body["already"])
        self.assertEqual((body["stage"], body["status"]), ("review", "reviewing"))
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "processing")
        stored = wakeup._receipts(self.review)["items"]
        self.assertIn("handoff:1:draft", stored)
        self.assertIn("handoff:1:review", stored)
        self.assertNotIn("handoff:1", stored)
        repeat = self.notes("confirm", "--json")
        self.assertTrue(json.loads(repeat.stdout)["already"])
        self.assertEqual(self.claims(), 2)

    def test_killed_claim_is_continued_by_confirm_and_one_listener_returns(self):
        store.handoff_submit(self.review, "Synthetic after kill")
        # claimed 先于领取日志落盘。只在真实领取返回后暂停，让父进程能确定地杀掉尚未交付的等待者。
        ready = self.review / "claim-complete"
        runner = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import notes
ready = Path(sys.argv.pop(1))
claim = notes.store.handoff_claim
def pause_after_claim(*args, **kwargs):
    item = claim(*args, **kwargs)
    if item is not None:
        ready.touch()
        sys.stdin.read(1)
    return item
notes.store.handoff_claim = pause_after_claim
sys.exit(notes.main())
"""
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                runner,
                str(SCRIPTS),
                str(ready),
                *self.wait_args("--timeout", "5", "--interval", "0.1"),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=CLEAN_ENV,
        )
        self.addCleanup(self.reap, proc)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not ready.exists() and proc.poll() is None:
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "等待者未完成领取")
        self.assertIsNone(proc.poll())
        self.assertEqual(self.batch()["status"], "claimed")
        self.assertEqual(self.claims(), 1)
        proc.kill()
        proc.wait(timeout=5)
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "unconfirmed")
        confirmed = self.notes("confirm")
        self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
        self.assertIn("Synthetic after kill", confirmed.stdout)
        self.assertEqual(self.claims(), 1)
        self.assertEqual(self.notes("done", "--seq", "1", "--summary", "continued").returncode, 0)
        listener_proc = subprocess.Popen(
            self.ensure_cmd(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=CLEAN_ENV
        )
        self.addCleanup(self.reap, listener_proc)
        self.wait_until_listening(listener_proc)
        duplicate = self.notes("ensure-wait", "--timeout", "1")
        self.assertEqual(duplicate.returncode, 10, duplicate.stdout + duplicate.stderr)
        state, pids = listener.listener_state(self.review, self.binding)
        self.assertEqual(state, "alive")
        self.assertEqual(pids, [listener_proc.pid])

    def test_stop_stays_stopped_and_rebinding_blocks_the_old_session(self):
        self.claim_once("Synthetic rebound")
        review_stop.begin(self.review)
        stopped = self.notes("ensure-wait", "--timeout", "1")
        self.assertEqual(stopped.returncode, 4, stopped.stdout + stopped.stderr)
        self.assertEqual(self.notes("confirm").returncode, 4)
        self.assertFalse((self.review / wakeup.RECEIPT_FILE).exists())
        review_stop.start(self.review)
        self.assertEqual(self.notes("confirm").returncode, 0)
        self.assertEqual(self.notes("done", "--seq", "1", "--summary", "done").returncode, 0)
        wakeup.bind_wait(self.review, "Codex", "session-b", replace=True)
        store.handoff_submit(self.review, "Synthetic for the new session")
        old = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                "claim",
                str(self.review),
                "--harness",
                HARNESS,
                "--session",
                SESSION,
            ],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
            timeout=30,
        )
        self.assertEqual(old.returncode, 2, old.stdout + old.stderr)
        old_confirm = self.notes("confirm")
        self.assertEqual(old_confirm.returncode, 2, old_confirm.stdout + old_confirm.stderr)
        new = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                "wait",
                str(self.review),
                "--timeout",
                "2",
                "--interval",
                "0.1",
                "--harness",
                "Codex",
                "--session",
                "session-b",
            ],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
            timeout=30,
        )
        self.assertEqual(new.returncode, 0, new.stdout + new.stderr)
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "unconfirmed")
        taken = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "notes.py"),
                "confirm",
                str(self.review),
                "--harness",
                "Codex",
                "--session",
                "session-b",
            ],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
            timeout=30,
        )
        self.assertEqual(taken.returncode, 0, taken.stdout + taken.stderr)
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "processing")
        self.assertEqual(self.notes("confirm").returncode, 2)

    def test_confirm_honors_locale_and_rejects_invalid_locale(self):
        empty_en = self.notes("confirm", "--locale", "en")
        self.assertEqual(empty_en.returncode, 3, empty_en.stdout + empty_en.stderr)
        self.assertIn("No in-progress batch", empty_en.stderr)
        bad_locale = self.notes("confirm", "--locale", "fr")
        self.assertEqual(bad_locale.returncode, 2, bad_locale.stdout + bad_locale.stderr)
        self.claim_once("Synthetic localized batch")
        confirmed = self.notes("confirm", "--locale", "en")
        self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
        self.assertIn("Handed to the agent: batch 1", confirmed.stdout)

    def test_desktop_cancelled_turn_and_stopped_ack_are_not_processing(self):
        binding = self.write_desktop_binding()
        store.handoff_submit(self.review, "Synthetic cancelled")
        self.record_delivery(binding, "received", messageId="msg-cancel", cancelState="confirmed")
        store.handoff_claim(self.review, by="Synthetic")
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual((receiver["state"], receiver["receipt"]), ("unconfirmed", "unconfirmed"))
        self.assertIsNone(serve.review_row("3" * 16, {"dir": str(self.review), "port": None})["receiptConfirmed"])
        with self.assertRaisesRegex(ValueError, "acknowledgement-delivery-mismatch"):
            wakeup.acknowledge(self.review, "handoff", 1, "msg-cancel", binding["threadId"])
        self.record_delivery(binding, "accepted", messageId="msg-live")
        review_stop.begin(self.review)
        with self.assertRaisesRegex(ValueError, "review-stopped"):
            wakeup.acknowledge(self.review, "handoff", 1, "msg-live", binding["threadId"])

    def test_multi_batch_failures_and_unconfirmed_claims_are_not_masked(self):
        self.claim_once("Synthetic first")
        doc = store.handoff_load(self.review)
        doc["items"].append({**doc["items"][0], "seq": 2, "status": "claimed", "message": "Synthetic second"})
        doc["seq"] = 2
        (self.review / store.HANDOFF_FILE).write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(self.notes("confirm", "--seq", "2").returncode, 0)
        # Batch 1 is still unconfirmed: confirming batch 2 must not report healthy processing.
        gap = wakeup.receiver_status(self.review)
        self.assertEqual((gap["state"], gap["seq"]), ("unconfirmed", 1))
        self.assertEqual(self.notes("confirm", "--seq", "1").returncode, 0)
        self.assertEqual(wakeup.receiver_status(self.review)["state"], "processing")

        # Desktop queued: a failed review delivery for seq 1 must not be masked by pending seq 2.
        binding = self.write_desktop_binding()
        (self.review / store.HANDOFF_FILE).unlink()
        store.handoff_submit(self.review, "Synthetic draft", target="review")
        store.handoff_claim(self.review, by="Synthetic")
        store.handoff_done(self.review, seq=1, by="Synthetic", mode="draft")
        store.handoff_submit(self.review, "Synthetic queued two")
        store.handoff_request_review(self.review, 1, "check again")
        wakeup._record(
            self.review,
            wakeup._key(binding, "handoff", 2),
            {"bindingId": binding["bindingId"], "seq": 2, "event": "handoff", "state": "received", "messageId": "m2"},
        )
        wakeup._record(
            self.review,
            wakeup._key(binding, "review", 1),
            {
                "bindingId": binding["bindingId"],
                "seq": 1,
                "event": "review",
                "state": "failed",
                "errorCode": "ConnectionRefusedError",
            },
        )
        failed = wakeup.receiver_status(self.review)
        self.assertEqual((failed["state"], failed["recovery"], failed["seq"]), ("unavailable", "event-bind", 1))

    def test_review_row_keeps_receipt_confirmed_while_next_batch_is_queued(self):
        self.claim_once("Synthetic active one")
        self.assertEqual(self.notes("confirm").returncode, 0)
        store.handoff_submit(self.review, "Synthetic queued two")
        row = serve.review_row("3" * 16, {"dir": str(self.review), "port": None})
        self.assertTrue(row["receiptConfirmed"])

    def test_wait_binding_can_confirm_claimed_analysis_round(self):
        _doc, note = store.add(self.review, {"page": 1, "text": "Synthetic analysis question"})
        _state, round_no = analysis_store.start(self.review, note["id"])
        waited = self.notes("wait", "--events", "analysis", "--timeout", "2", "--interval", "0.1")
        self.assertEqual(waited.returncode, 0, waited.stdout + waited.stderr)
        gap = wakeup.receiver_status(self.review)
        self.assertEqual((gap["state"], gap["recovery"], gap["seq"]), ("unconfirmed", "confirm", round_no))
        confirmed = self.notes("confirm", "--json")
        self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
        payload = json.loads(confirmed.stdout)
        self.assertEqual((payload["confirmed"], payload["event"], payload["seq"]), (True, "analysis", round_no))
        ok = wakeup.receiver_status(self.review)
        self.assertEqual((ok["state"], ok["receipt"], ok["seq"]), ("processing", "confirmed", round_no))

    def test_confirm_backfills_missing_base_snapshot_and_refuses_newer_format(self):
        report = self.review / "report.html"
        report.write_text("<p>Synthetic v1</p>", encoding="utf-8")
        (self.review / "review.json").write_text(
            json.dumps({"reviewId": "3" * 16, "sources": {"report": str(report)}}), encoding="utf-8"
        )
        store.handoff_submit(self.review, "Synthetic two-stage", target="review")
        store.handoff_claim(self.review, by="Synthetic")
        self.assertFalse((self.review / ".snapshots/batch-1/base/report").exists())
        confirmed = self.notes("confirm")
        self.assertEqual(confirmed.returncode, 0, confirmed.stdout + confirmed.stderr)
        self.assertTrue((self.review / ".snapshots/batch-1/base/report").exists())

        # Newer format version must fail before writing a new receipt.
        self.assertEqual(self.notes("done", "--seq", "1", "--summary", "done").returncode, 0)
        store.handoff_request_review(self.review, 1, "check")
        store.handoff_claim(self.review, by="Synthetic")
        (self.review / "review.json").write_text(
            json.dumps({"reviewId": "3" * 16, "format": {"report": "docx", "version": 999}}), encoding="utf-8"
        )
        refused = self.notes("confirm")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIsNone(wakeup.session_receipt(self.review, self.binding, 1, "review"))

    def write_desktop_binding(self):
        binding = {
            "version": wakeup.SCHEMA,
            "adapter": "codex-desktop",
            "bindingId": "11111111-1111-4111-8111-111111111111",
            "reviewId": "3" * 16,
            "reviewDir": str(self.review.resolve()),
            "threadId": "22222222-2222-4222-8222-222222222222",
            "socketPath": str((self.review / "missing.sock").resolve()),
            "boundAt": "2026-01-01T00:00:00Z",
        }
        wakeup._write(self.review / wakeup.BINDING_FILE, binding)
        return binding

    def record_delivery(self, binding, state, **fields):
        wakeup._record(
            self.review,
            wakeup._key(binding, "handoff", 1),
            {"bindingId": binding["bindingId"], "seq": 1, "event": "handoff", "state": state, **fields},
        )

    def statuses(self):
        return [item["status"] for item in store.handoff_load(self.review)["items"]]

    def status_of(self, seq):
        return next(item["status"] for item in store.handoff_load(self.review)["items"] if item["seq"] == seq)

    def wait_args(self, *args):
        return [
            "wait",
            *args,
            str(self.review),
            "--harness",
            HARNESS,
            "--session",
            SESSION,
        ]

    def ensure_cmd(self):
        return [
            sys.executable,
            str(SCRIPTS / "notes.py"),
            "ensure-wait",
            str(self.review),
            "--harness",
            HARNESS,
            "--session",
            SESSION,
        ]

    def wait_until_listening(self, proc):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state, pids = listener.listener_state(self.review, self.binding)
            if state == "alive" and proc.pid in pids:
                return
            self.assertIsNone(proc.poll(), "ensure-wait exited before it became the listener")
            time.sleep(0.05)
        self.fail(listener.listener_state(self.review, self.binding))

    def reap(self, proc):
        if proc.poll() is None:
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError):
            proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
