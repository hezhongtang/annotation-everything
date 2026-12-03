"""Bound-session listener restore through real `notes.py` processes; synthetic reviews only."""

from __future__ import annotations

from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill/annotation-everything/scripts"
sys.path.insert(0, str(SCRIPTS))
os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")  # 测试不碰用户真实的审阅台账

import analysis_store  # noqa: E402
import fsutil  # noqa: E402
import ledger  # noqa: E402
import listener  # noqa: E402
import notes as notes_cli  # noqa: E402
import notes_store as store  # noqa: E402
import review_stop  # noqa: E402
import serve  # noqa: E402
import wakeup  # noqa: E402

sys.path.insert(0, str(ROOT))
import host_isolation  # noqa: E402

host_isolation.require_for_module(__name__)

HARNESS, SESSION = "Claude Code", "session-a"
_POSIX = os.name != "nt"
# 子进程只从参数拿身份：清掉可能来自宿主的接收方环境变量
CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ("AE_HARNESS", "AE_SESSION_ID", "CODEX_THREAD_ID")}


class ListenerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-listener-")
        self.addCleanup(self.temp.cleanup)
        self.review = Path(self.temp.name) / "review"
        self.review.mkdir()
        (self.review / "review.json").write_text(json.dumps({"reviewId": "2" * 16}), encoding="utf-8")
        self.procs = []
        self.addCleanup(self.reap)
        self.binding = wakeup.bind_wait(self.review, HARNESS, SESSION)
        review_stop.start(self.review)

    def reap(self):
        for proc in self.procs:
            if proc.poll() is None:
                with_kill(proc.pid)
            try:
                proc.communicate(timeout=5)
            except (subprocess.TimeoutExpired, ValueError):
                pass

    # ---------- helpers ----------
    def argv(self, harness=HARNESS, session=SESSION):
        return [sys.executable, str(SCRIPTS / "notes.py"), "ensure-wait", str(self.review)] + (
            ["--harness", harness, "--session", session] if harness else []
        )

    def cli_args(self, *extra):
        run = subprocess.run(self.argv() + list(extra), capture_output=True, text=True, env=CLEAN_ENV, timeout=30)
        return run.returncode, run.stdout

    def cli(self, **kwargs):
        run = subprocess.run(self.argv(**kwargs), capture_output=True, text=True, env=CLEAN_ENV, timeout=30)
        return run.returncode, (json.loads(run.stdout) if run.stdout.strip().startswith("{") else run.stdout)

    def spawn(self, argv=None):
        proc = subprocess.Popen(
            argv or self.argv(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=CLEAN_ENV
        )
        self.procs.append(proc)
        return proc

    def start_listener(self, argv=None):
        """A foreground `ensure-wait` that became the listener: its own fresh mark is up."""
        proc = self.spawn(argv)
        deadline = time.monotonic() + 15
        while proc.pid not in self.live_pids() and time.monotonic() < deadline:
            self.assertIsNone(proc.poll(), "ensure-wait exited instead of becoming the listener")
            time.sleep(0.05)
        self.assertIn(proc.pid, self.live_pids())
        return proc

    def marks(self):
        out = []
        for path in self.review.glob(ledger.WAIT_PREFIX + "*.json"):
            out.append(json.loads(path.read_text(encoding="utf-8")))
        return out

    def live_pids(self):
        return [m["pid"] for m in self.marks() if isinstance(m, dict) and ledger.pid_alive(m["pid"])]

    def state(self):
        return listener.listener_state(self.review, self.binding)[0]

    def fake_mark(self, pid, **fields):
        mark = {
            "version": 1,
            "pid": pid,
            **wakeup.binding_identity(self.binding),
            "bindingId": self.binding["bindingId"],
        }
        path = ledger.wait_file(self.review, pid)
        path.write_text(json.dumps({**mark, **fields}), encoding="utf-8")
        return path

    def server_notice(self):
        err = io.StringIO()
        with patch.dict(os.environ, {"AE_HARNESS": "Other", "AE_SESSION_ID": "elsewhere"}), redirect_stderr(err):
            serve._report_listener(self.review)
        return err.getvalue()

    # ---------- liveness states ----------
    def test_states_are_distinct(self):
        self.assertEqual(self.state(), "missing")
        mark = self.fake_mark(os.getpid(), expiresAt=time.time() + 60)
        self.assertEqual(self.state(), "alive")
        self.fake_mark(os.getpid(), expiresAt=time.time() - 1)
        self.assertEqual(self.state(), "stale")  # pid in use, but no listener holds the lock: e.g. a reused pid
        self.fake_mark(os.getpid())  # no expiry: never alive
        self.assertEqual(self.state(), "stale")
        self.fake_mark(os.getpid(), bindingId="x", expiresAt=time.time() + 60)
        self.assertEqual(self.state(), "missing")
        with listener.hold(self.review, self.binding["bindingId"]) as held:
            self.assertTrue(held)
            self.assertEqual(self.state(), "alive")  # lock held, mark not published yet: starting up
            self.fake_mark(os.getpid(), expiresAt=time.time() - 1)
            self.assertEqual(self.state(), "unresponsive")  # lock held, mark expired: suspended or hung
        mark.unlink()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        stale_dead = self.fake_mark(dead.pid, expiresAt=time.time() + 60)
        self.assertEqual(self.state(), "exited")
        listener.listener_state(self.review, self.binding, clean=True)
        self.assertFalse(stale_dead.exists())

    def test_malformed_marks_are_ignored(self):
        for pid, body in ((101, "[]"), (102, '"x"'), (103, '{"pid": "103"}'), (104, "{")):
            ledger.wait_file(self.review, pid).write_text(body, encoding="utf-8")
        self.assertEqual(self.state(), "missing")
        self.assertEqual(
            listener.public_status(self.review), {"state": "missing", "listener": "missing", "batch": "none"}
        )
        self.assertEqual(listener.inspect(self.review, HARNESS, SESSION)["state"], "missing")

    def test_status_and_page_share_one_liveness_definition(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        self.fake_mark(dead.pid, expiresAt=time.time() + 60)
        self.assertEqual(wakeup.waiting_state(self.review, self.binding), "exited")
        receiver = wakeup.receiver_status(self.review)
        self.assertEqual((receiver["state"], receiver["listener"]), ("idle", "exited"))
        with listener.hold(self.review, self.binding["bindingId"]):  # starting up: lock held, mark not yet written
            self.assertEqual(wakeup.receiver_status(self.review)["state"], "waiting")
        ledger.wait_file(self.review, dead.pid).unlink()
        self.assertNotIn("listener", wakeup.receiver_status(self.review))  # a clean stop needs no detail

    def test_public_status_reports_the_queue_and_checks_in_inspect_order(self):
        self.assertEqual(listener.public_status(self.review)["batch"], "none")
        store.handoff_submit(self.review, "synthetic queued")
        self.assertEqual(
            listener.public_status(self.review), {"state": "missing", "listener": "missing", "batch": "pending"}
        )
        store.handoff_claim(self.review, by="synthetic")
        self.assertEqual(listener.public_status(self.review)["state"], "in-progress")
        review_stop.begin(self.review)
        self.assertEqual(listener.public_status(self.review), {"state": "stopped"})
        self.assertEqual(listener.inspect(self.review, HARNESS, SESSION)["state"], "stopped")
        desktop = {**self.binding, "adapter": "codex-desktop", "threadId": "synthetic-thread"}
        with patch.object(wakeup, "load_binding", return_value=desktop):
            self.assertEqual(
                listener.public_status(self.review), {"state": "stopped"}
            )  # stopped wins for every adapter
        review_stop.start(self.review)
        with patch.object(wakeup, "load_binding", return_value=desktop):
            self.assertEqual(listener.public_status(self.review), {"state": "event-adapter"})

    # ---------- restore without duplicates ----------
    def test_restore_after_sigkill_has_current_identity_and_is_single(self):
        first = self.start_listener()
        mark = next(m for m in self.marks() if m["pid"] == first.pid)
        self.assertEqual(
            (mark["bindingId"], mark["harness"], mark["sessionId"]),
            (self.binding["bindingId"], HARNESS, SESSION),
        )
        os.kill(first.pid, signal.SIGKILL if _POSIX else signal.SIGTERM)
        first.communicate(timeout=10)
        self.assertEqual(self.state(), "exited")  # its mark is left behind, its lock is gone
        second = self.start_listener()
        self.assertEqual(self.live_pids(), [second.pid])

    def test_repeated_ensure_does_not_duplicate(self):
        proc = self.start_listener()
        for _ in range(3):
            code, out = self.cli()
            self.assertEqual(code, 10, out)  # not 0: returning at once must not look like received work
            self.assertEqual((out["state"], out["pids"]), ("alive", [proc.pid]))
        self.assertEqual(self.live_pids(), [proc.pid])

    def test_concurrent_ensure_wait_starts_a_single_listener(self):
        procs = [self.spawn() for _ in range(3)]
        deadline = time.monotonic() + 20
        while sum(p.poll() is None for p in procs) > 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        running = [p for p in procs if p.poll() is None]
        self.assertEqual(len(running), 1)
        for proc in procs:
            if proc is running[0]:
                continue
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 10, err)
            self.assertEqual(json.loads(out)["state"], "alive")
        deadline = time.monotonic() + 10
        while running[0].pid not in self.live_pids() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.live_pids(), [running[0].pid])

    @unittest.skipUnless(_POSIX, "SIGSTOP is POSIX-only")
    def test_suspended_listener_is_reported_not_duplicated(self):
        proc = self.start_listener()
        os.kill(proc.pid, signal.SIGSTOP)
        self.addCleanup(with_kill, proc.pid)
        self.fake_mark(proc.pid, expiresAt=time.time() - 1, stage="any")  # the stopped process cannot refresh it
        self.assertEqual(self.state(), "unresponsive")
        code, out = self.cli()
        self.assertEqual(code, 6, out)
        self.assertEqual((out["state"], out["pids"]), ("unresponsive", [proc.pid]))
        self.assertEqual(self.live_pids(), [proc.pid])
        notice = self.server_notice()
        self.assertIn(str(proc.pid), notice)
        self.assertIn("ensure-wait", notice)

    def test_stale_mark_of_a_reused_pid_is_restored(self):
        reused = self.fake_mark(os.getpid(), expiresAt=time.time() - 1)
        self.addCleanup(reused.unlink)
        self.assertEqual(self.state(), "stale")
        proc = self.start_listener()
        self.assertEqual(listener.listener_state(self.review, self.binding), ("alive", [proc.pid]))

    # ---------- work reaches the bound session ----------
    def test_backlog_is_received_by_the_foreground_listener(self):
        store.handoff_submit(self.review, "synthetic backlog")
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertIn("synthetic backlog", out)
        self.assertEqual(store.handoff_state(self.review, full=False).get("claimed"), 1)

    def test_queued_analysis_round_is_received_not_swallowed(self):
        _doc, note = store.add(self.review, {"page": 1, "text": "synthetic analysis question"})
        analysis_store.start(self.review, note["id"])
        self.assertEqual(listener.inspect(self.review, HARNESS, SESSION)["batch"], "pending")
        code, out = self.cli()
        self.assertEqual(code, 0)
        self.assertIn("synthetic analysis question", out)
        self.assertTrue(analysis_store.has_claimed_round(self.review))

    def test_new_submit_makes_the_foreground_listener_return(self):
        proc = self.start_listener()
        store.handoff_submit(self.review, "synthetic later")
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn("synthetic later", out)

    def test_ensure_wait_accepts_a_bounded_wait(self):
        code, _out = self.cli_args("--timeout", "0.5", "--interval", "0.1", "--by", "synthetic-agent")
        self.assertEqual(code, 3)  # wait's own timeout code
        self.assertEqual(self.state(), "missing")

    def test_ensure_wait_passes_wait_options(self):
        with patch.object(notes_cli, "wait", return_value=0) as wait, redirect_stderr(io.StringIO()):
            notes_cli.main(
                ["ensure-wait", str(self.review), "--harness", HARNESS, "--session", SESSION]
                + ["--timeout", "30", "--by", "synthetic-agent", "--stage", "review"]
            )
        args, kwargs = wait.call_args
        self.assertEqual(args[1], 30)
        self.assertEqual((kwargs["by"], kwargs["stage"], kwargs["events"]), ("synthetic-agent", "review", "analysis"))

    def test_ensure_wait_waits_with_the_callers_identity(self):
        with patch.object(notes_cli, "wait", return_value=0) as wait, redirect_stderr(io.StringIO()):
            code = notes_cli.main(["ensure-wait", str(self.review), "--harness", HARNESS, "--session", SESSION])
        self.assertEqual(code, 0)
        kwargs = wait.call_args.kwargs
        self.assertEqual((kwargs["harness"], kwargs["session"], kwargs["listener_held"]), (HARNESS, SESSION, True))
        self.assertEqual(self.state(), "missing")  # the listener lock is released with the listener

    # ---------- service start / continue ----------
    def test_server_notice_command_runs_as_printed(self):
        notice = self.server_notice()  # the server's own identity env must not matter
        command = listener.ensure_command(self.review, self.binding)
        self.assertIn(fsutil.join_cli(command), notice)
        self.assertEqual(command[-4:], ["--harness", HARNESS, "--session", SESSION])
        self.assertEqual(self.marks(), [])  # the server only reports; it never starts a waiter
        self.start_listener(command)  # copied as printed, without any identity env

    def test_server_notice_is_silent_when_listener_alive(self):
        self.start_listener()
        self.assertEqual(self.server_notice(), "")

    def test_server_notice_mentions_backlog_and_in_progress(self):
        store.handoff_submit(self.review, "synthetic backlog")
        command = fsutil.join_cli(listener.ensure_command(self.review, self.binding))
        with patch.object(serve, "T", side_effect=lambda key, **kw: key):
            notice = self.server_notice()
        self.assertEqual(notice.split(), ["serve.listener.missing", "serve.listener.backlog"])
        store.handoff_claim(self.review, by="synthetic")
        self.assertIn(command, self.server_notice())
        with patch.object(serve, "T", side_effect=lambda key, **kw: key):
            self.assertEqual(self.server_notice().split(), ["serve.listener.inProgress"])

    def test_server_notice_reports_a_failed_check(self):
        with patch.object(listener, "inspect", side_effect=OSError("synthetic")):
            notice = self.server_notice()
        self.assertIn("OSError", notice)

    # ---------- refusals ----------
    def test_in_progress_batch_is_not_preempted(self):
        store.handoff_submit(self.review, "synthetic claimed")
        store.handoff_claim(self.review, by="synthetic")
        code, out = self.cli()
        self.assertEqual((code, out["state"]), (5, "in-progress"))
        self.assertEqual(self.marks(), [])

    def test_mismatched_or_absent_binding_is_not_taken_over(self):
        code, out = self.cli(session="another-session")
        self.assertEqual((code, out["state"]), (2, "binding-mismatch"))
        code, out = self.cli(harness=None)  # no identity at all
        self.assertEqual((code, out["state"]), (2, "binding-mismatch"))
        self.assertEqual(self.marks(), [])
        (self.review / wakeup.BINDING_FILE).unlink()
        code, out = self.cli()
        self.assertEqual((code, out["state"]), (2, "unbound"))
        self.assertEqual(self.marks(), [])

    def test_explicit_stop_keeps_listener_stopped_until_start(self):
        proc = self.start_listener()
        review_stop.begin(self.review)  # what a stop request does first: the review stops accepting work
        proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 4)
        code, out = self.cli()
        self.assertEqual((code, out["state"]), (4, "stopped"))
        self.assertEqual(self.live_pids(), [])
        self.assertEqual(self.server_notice(), "")
        review_stop.start(self.review)
        self.start_listener()


def with_kill(pid):
    try:
        if _POSIX:
            os.kill(pid, signal.SIGCONT)
        os.kill(pid, signal.SIGKILL if _POSIX else signal.SIGTERM)
    except OSError:
        pass


if __name__ == "__main__":
    unittest.main()
