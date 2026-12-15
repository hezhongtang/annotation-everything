"""Bound-session listener restore through real `notes.py` processes; synthetic reviews only."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill/annotation-everything/scripts"
sys.path.insert(0, str(SCRIPTS))
os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")  # 测试不碰用户真实的审阅台账

import analysis_store  # noqa: E402
import fsutil  # noqa: E402
import i18n  # noqa: E402
import ledger  # noqa: E402
import listener  # noqa: E402
import notes as notes_cli  # noqa: E402
import notes_store as store  # noqa: E402
import review_overview  # noqa: E402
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

    def wait_argv(self, *extra):
        """A claiming `notes.py wait` of the bound identity started directly, not through ensure-wait."""
        return [sys.executable, str(SCRIPTS / "notes.py"), "wait", str(self.review)] + (
            ["--harness", HARNESS, "--session", SESSION] + list(extra)
        )

    def lock(self):
        return listener.lock_path(self.review, self.binding["bindingId"])

    def holding(self, seconds):
        """Hold the listener lock in a thread, as another listener would, and release it after `seconds`."""
        held = threading.Event()

        def run():
            with listener.hold(self.review, self.binding["bindingId"]) as ok:
                self.assertTrue(ok)
                held.set()
                time.sleep(seconds)

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.assertTrue(held.wait(5))
        return thread

    def hold_elsewhere(self):
        """Another process takes the listener lock and has not written its own mark yet: a listener starting up."""
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import listener\n"
            "with listener.hold(sys.argv[2], sys.argv[3]) as held:\n"
            "    print('held' if held else 'busy', flush=True); sys.stdin.read()\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code, str(SCRIPTS), str(self.review), self.binding["bindingId"]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=CLEAN_ENV,
        )
        self.procs.append(proc)
        self.assertEqual(proc.stdout.readline().strip(), "held")
        return proc

    def probing(self, seconds):
        """A status probe holds the listener lock shared for `seconds`, as a descheduled or stopped one would."""
        lock = self.lock()
        lock.touch(mode=0o600)
        started = threading.Event()

        def probe():
            with fsutil.flocked(lock, nonblocking=True, create=False):
                started.set()
                time.sleep(seconds)

        thread = threading.Thread(target=probe)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.assertTrue(started.wait(5))

    def wait_for_mark(self, proc):
        deadline = time.monotonic() + 15
        while proc.pid not in self.live_pids() and time.monotonic() < deadline:
            self.assertIsNone(proc.poll(), "wait exited before publishing its mark")
            time.sleep(0.05)
        return next(m for m in self.marks() if m["pid"] == proc.pid)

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
            "stage": "any",
            "events": "analysis",
            **wakeup.binding_identity(self.binding),
            "bindingId": self.binding["bindingId"],
        }
        path = ledger.wait_file(self.review, pid)
        path.write_text(json.dumps({**mark, **fields}), encoding="utf-8")
        os.chmod(path, 0o600)  # wait writes its marks private; others are not trusted
        return path

    def bystander(self):
        """A live process that is not a waiter: stands in for a reused pid."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.procs.append(proc)
        return proc.pid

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
        wrong_version = self.fake_mark(os.getpid(), version=2, expiresAt=time.time() + 60)
        self.assertEqual(self.state(), "missing")
        wrong_version.unlink()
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
        self.assertEqual((receiver["state"], receiver["listener"]), ("unavailable", "exited"))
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
        reused = self.fake_mark(self.bystander(), expiresAt=time.time() - 1)
        self.assertEqual(self.state(), "stale")
        proc = self.start_listener()
        self.assertEqual(listener.listener_state(self.review, self.binding), ("alive", [proc.pid]))
        self.assertTrue(reused.exists())  # stop must still account for a possible paused waiter

    @unittest.skipUnless(_POSIX, "SIGSTOP is POSIX-only")
    def test_takeover_preserves_a_suspended_waiter_for_stop(self):
        holder = self.start_listener()
        other = self.spawn(self.wait_argv("--events", "analysis", "--interval", "0.2"))
        first = self.wait_for_mark(other)
        # The first heartbeat proves the second waiter left the dispatch lock and reached its polling loop.
        deadline = time.monotonic() + 12
        while self.wait_for_mark(other)["expiresAt"] == first["expiresAt"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        os.kill(other.pid, signal.SIGSTOP)
        with_kill(holder.pid)
        holder.communicate(timeout=10)
        self.fake_mark(other.pid, expiresAt=time.time() - 1)
        code, _ = self.cli_args("--timeout", "0.3", "--interval", "0.1")
        self.assertEqual(code, 3)
        self.assertEqual(review_stop._live_waiters(self.review), [other.pid])
        self.assertTrue(serve.read_wait(self.review))  # vault must still see the suspended process

    def test_legacy_wait_scope_does_not_start_a_second_listener(self):
        pid = self.bystander()
        mark = self.fake_mark(pid, expiresAt=time.time() + 60)
        old = json.loads(mark.read_text())
        del old["events"]
        mark.write_text(json.dumps(old))
        code, out = self.cli_args("--timeout", "1")
        self.assertEqual(code, 8, out)
        result = json.loads(out)
        self.assertEqual((result["state"], result["pids"]), ("legacy-waiter", [pid]))
        self.assertIn(str(pid), self.server_notice())
        self.assertEqual(self.live_pids(), [pid])
        self.start_listener(self.wait_argv("--events", "analysis"))
        code, out = self.cli()
        self.assertEqual((code, out["legacy"]), (10, [pid]))
        self.assertIn(str(pid), self.server_notice())

    # ---------- lock probes and the holder ----------
    def test_a_status_probe_is_not_taken_for_a_listener(self):
        lock = self.lock()
        lock.touch(mode=0o600)
        with fsutil.flocked(lock, nonblocking=True, create=False):  # a page or status probe holds it right now
            self.assertEqual(self.state(), "missing")
            self.assertEqual(listener.public_status(self.review)["listener"], "missing")
        self.probing(0.05)
        with listener.ensure(self.review, HARNESS, SESSION) as result:
            self.assertEqual(result["state"], "restoring")  # took the lock once the probe let go

    def test_a_stalled_status_probe_is_waited_out(self):
        self.probing(listener.HOLD_SECONDS * 2.5)  # outlasts one attempt at the lock
        with listener.ensure(self.review, HARNESS, SESSION) as result:
            self.assertEqual(result["state"], "restoring")

    def test_a_lock_that_stays_busy_without_a_listener_is_an_error(self):
        with patch.object(listener, "RESERVE_SECONDS", 0.5):
            self.probing(2)  # e.g. a stopped probe: nobody holds the lock exclusively
            with listener.ensure(self.review, HARNESS, SESSION) as result:
                self.assertEqual(result["state"], "lock-failed")  # never alive without a listener
                self.assertTrue(result["reason"])
        self.assertEqual(self.marks(), [])

    def test_takeover_start_up_blames_no_reused_pid(self):
        reused = self.bystander()
        self.fake_mark(reused, expiresAt=time.time() - 1)  # left by a killed listener; its pid now runs something else
        self.assertEqual(listener.listener_state(self.review, self.binding), ("stale", [reused]))
        holder = self.hold_elsewhere()  # a new listener has the lock and has not written its mark yet
        self.assertEqual(listener.listener_state(self.review, self.binding), ("alive", []))
        code, out = self.cli()
        self.assertEqual((code, out["state"], out["pids"]), (10, "alive", [holder.pid]), out)
        self.assertNotIn(str(reused), self.server_notice())

    def test_a_listener_on_its_way_out_is_replaced(self):
        holder = self.hold_elsewhere()  # its mark is gone and it is about to let go of the lock, as wait exits
        inspect = listener.inspect

        def release_after_inspect(*args, **kwargs):
            result = inspect(*args, **kwargs)  # it saw the holder: alive, no pids
            threading.Timer(0.05, holder.stdin.close).start()
            return result

        with patch.object(listener, "HOLD_SECONDS", 5), patch.object(listener, "inspect", release_after_inspect):
            with listener.ensure(self.review, HARNESS, SESSION) as result:
                self.assertEqual((result["state"], result["listener"]), ("restoring", "exited"))

    def test_a_broken_listener_lock_is_an_error_not_a_listener(self):
        self.lock().mkdir()  # the lock file cannot be opened
        code, out = self.cli()
        self.assertEqual((code, out["state"]), (7, "lock-failed"), out)
        self.assertTrue(out["reason"])
        self.assertEqual(self.marks(), [])

    @unittest.skipUnless(_POSIX, "POSIX links and permission bits")
    def test_unsafe_listener_lock_never_changes_another_file(self):
        target = self.review / "synthetic.txt"
        target.write_bytes(b"preserve")
        target.chmod(0o600)
        for kind in ("symlink", "hardlink", "public"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.lock().symlink_to(target)
                elif kind == "hardlink":
                    os.link(target, self.lock())
                else:
                    self.lock().write_bytes(b"preserve")
                    self.lock().chmod(0o644)
                code, out = self.cli_args("--timeout", "1")
                self.assertEqual((code, json.loads(out)["state"]), (7, "lock-failed"))
                self.assertEqual(self.lock().read_bytes(), b"preserve")
                self.lock().unlink()
                self.assertEqual(target.read_bytes(), b"preserve")

    def test_dispatch_lock_failure_prevents_reservation(self):
        with patch.object(wakeup, "dispatch_lock", side_effect=OSError("unavailable")):
            with listener.ensure(self.review, HARNESS, SESSION) as result:
                self.assertEqual(result["state"], "lock-failed")
        self.assertFalse(self.lock().exists())

    @unittest.skipUnless(_POSIX, "file modes and symlinks are checked the POSIX way here")
    def test_marks_that_are_not_private_are_ignored(self):
        mark = self.fake_mark(os.getpid(), expiresAt=time.time() + 60)
        self.assertEqual(self.state(), "alive")
        os.chmod(mark, 0o644)  # a mark that others can read or write is not trusted
        self.assertEqual(self.state(), "missing")
        target = self.review / "elsewhere.json"
        mark.rename(target)
        os.chmod(target, 0o600)
        mark.symlink_to(target)
        self.assertEqual(self.state(), "missing")

    # ---------- what the listener covers ----------
    def test_a_waiter_that_misses_analysis_rounds_or_a_stage_is_not_the_listener(self):
        for extra in ((), ("--events", "analysis", "--stage", "draft")):
            with self.subTest(extra=extra):
                waiter = self.spawn(self.wait_argv(*extra))
                mark = self.wait_for_mark(waiter)
                self.assertEqual(mark.get("events"), "analysis" if extra else "batches")
                self.assertEqual(wakeup.receiver_status(self.review)["state"], "waiting")  # it does receive batches
                self.assertEqual(listener.inspect(self.review, HARNESS, SESSION)["state"], "missing")
                with patch.object(serve, "T", side_effect=lambda key, **kw: f"{key} {kw.get('pids')}"):
                    self.assertEqual(self.server_notice().split(), ["serve.listener.limited", str(waiter.pid)])
                with listener.ensure(self.review, HARNESS, SESSION) as result:
                    # named, so that the agent can end one that an old host process left behind
                    self.assertEqual((result["state"], result["limited"]), ("restoring", [waiter.pid]))
                with_kill(waiter.pid)
                waiter.communicate(timeout=10)

    def test_a_full_wait_started_directly_is_the_listener(self):
        waiter = self.spawn(self.wait_argv("--events", "analysis"))
        mark = self.wait_for_mark(waiter)
        self.assertEqual((mark["events"], mark["stage"]), ("analysis", "any"))
        code, out = self.cli()
        self.assertEqual((code, out["pids"]), (10, [waiter.pid]), out)
        with_kill(waiter.pid)
        waiter.communicate(timeout=10)
        self.assertEqual(self.state(), "exited")

    def test_overview_offers_ensure_wait_for_a_wait_binding(self):
        rid = "2" * 16
        self.assertEqual(
            review_overview.wait_command(rid, hook=False, receiver={"adapter": "wait"}), "notes.py ensure-wait 22222222"
        )
        self.assertEqual(review_overview.wait_command(rid, hook=False, receiver=None), "notes.py wait 22222222")
        self.assertIsNone(review_overview.wait_command(rid, hook=True, receiver={"adapter": "wait"}))

    def test_list_offers_the_bound_sessions_ensure_wait(self):
        ledger.register("2" * 16, self.review)
        store.handoff_submit(self.review, "synthetic unattended")
        with redirect_stdout(io.StringIO()) as out:
            serve.list_reviews(self.review.parent, False)
        hint = next(line for line in out.getvalue().splitlines() if "notes.py" in line)
        self.assertTrue(hint.endswith(self.printed_command()), hint)  # the same command as the start report

    def test_list_does_not_prescribe_claiming_wait_for_desktop_events(self):
        ledger.register(self.binding["reviewId"], self.review)
        store.handoff_submit(self.review, "synthetic event")
        desktop = {**self.binding, "adapter": "codex-desktop", "threadId": "synthetic-thread"}
        with patch.object(wakeup, "load_binding", return_value=desktop), redirect_stdout(io.StringIO()) as out:
            serve.list_reviews(self.review.parent, False)
        self.assertNotIn("notes.py", out.getvalue())
        self.assertIn(serve.T("serve.listener.eventPending"), out.getvalue())

    def test_invalid_binding_does_not_suggest_an_adapter(self):
        ledger.register(self.binding["reviewId"], self.review)
        store.handoff_submit(self.review, "synthetic pending")
        (self.review / wakeup.BINDING_FILE).write_text("{}")
        with redirect_stdout(io.StringIO()) as out:
            serve.list_reviews(self.review.parent, False)
        self.assertIn(serve.T("serve.listener.receiverError"), out.getvalue())
        self.assertNotIn("notes.py", out.getvalue())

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
        identity = ["ensure-wait", str(self.review), "--harness", HARNESS, "--session", SESSION]
        with patch.object(notes_cli, "wait", return_value=0) as wait, redirect_stderr(io.StringIO()):
            notes_cli.main(identity + ["--timeout", "30", "--by", "synthetic-agent"])
            args, kwargs = wait.call_args
            with self.assertRaises(SystemExit):  # the listener always takes every stage
                notes_cli.main(identity + ["--stage", "review"])
        self.assertEqual(args[1], 30)
        self.assertEqual((kwargs["by"], kwargs["stage"], kwargs["events"]), ("synthetic-agent", "any", "analysis"))

    def test_ensure_wait_waits_with_the_callers_identity(self):
        with patch.object(notes_cli, "wait", return_value=0) as wait, redirect_stderr(io.StringIO()):
            code = notes_cli.main(["ensure-wait", str(self.review), "--harness", HARNESS, "--session", SESSION])
        self.assertEqual(code, 0)
        kwargs = wait.call_args.kwargs
        self.assertEqual((kwargs["harness"], kwargs["session"]), (HARNESS, SESSION))
        self.assertEqual(kwargs["listener_binding_id"], self.binding["bindingId"])
        self.assertEqual(self.state(), "missing")  # the listener lock is released with the listener

    def test_ensure_wait_rechecks_the_reserved_binding_before_first_poll(self):
        store.handoff_submit(self.review, "synthetic pending")
        wait = notes_cli.wait

        def change_binding(*args, **kwargs):
            (self.review / wakeup.BINDING_FILE).unlink()
            if rebind:
                wakeup.bind_wait(self.review, HARNESS, SESSION)
            return wait(*args, **kwargs)

        for rebind in (True, False):
            with (
                self.subTest(rebind=rebind),
                patch.object(notes_cli, "wait", change_binding),
                redirect_stderr(io.StringIO()),
            ):
                code = notes_cli.main(
                    ["ensure-wait", str(self.review), "--harness", HARNESS, "--session", SESSION, "--timeout", "1"]
                )
                self.assertEqual(code, 2)
                self.assertEqual(store.handoff_load(self.review)["items"][0]["status"], "pending")
                self.assertEqual(self.marks(), [])

    # ---------- service start / continue ----------
    def printed_command(self):
        """The ensure-wait command the server prints: a plain interpreter name, then the binding's own arguments."""
        return f"{fsutil.python_cli()} {fsutil.join_cli(listener.ensure_command(self.review, self.binding)[1:])}"

    def test_server_notice_command_runs_as_printed(self):
        notice = self.server_notice()  # the server's own identity env must not matter
        self.assertIn(self.printed_command(), notice)
        argv = fsutil.split_cli(self.printed_command())
        self.assertEqual(argv[-4:], ["--harness", HARNESS, "--session", SESSION])
        self.assertEqual(self.marks(), [])  # the server only reports; it never starts a waiter
        self.start_listener([sys.executable, *argv[1:]])  # copied as printed, without any identity env

    def test_server_notice_command_starts_with_a_plain_interpreter_name(self):
        # a quoted interpreter path at the start of a line is an expression in PowerShell, not a command
        with patch.object(listener.sys, "executable", "/opt/Synthetic Python/bin/python3"):
            with patch.object(serve, "T", side_effect=lambda key, **kw: kw.get("command", "")):
                notice = self.server_notice()
        self.assertTrue(notice.startswith(fsutil.python_cli() + " "), notice)
        self.assertNotIn("Synthetic Python", notice)

    def test_running_service_resumes_with_listener_status_and_command(self):
        (self.review / "index.html").write_text("<title>synthetic</title>")
        self.start_listener()
        url = "http://127.0.0.1:43901/"
        health = {"features": ["receiver-binding"], "receiver": {"bindingId": self.binding["bindingId"]}}
        with (
            patch.object(serve, "plan_port", return_value=(43901, 43901, {})),
            patch.object(serve, "bind", return_value=(None, url, [])),
            patch.object(serve, "probe", return_value=health),
            patch.object(serve, "resume_running_review", return_value=True) as resume,
            redirect_stderr(io.StringIO()) as err,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(serve.serve(self.review, None, False, False), 0)
        resume.assert_called_once()
        self.assertIn(self.printed_command(), err.getvalue())
        self.assertEqual(len(self.live_pids()), 1)

    def test_pending_work_with_unresponsive_listener_is_reported(self):
        self.fake_mark(os.getpid(), expiresAt=time.time() - 1)
        store.handoff_submit(self.review, "synthetic backlog")
        with (
            listener.hold(self.review, self.binding["bindingId"]),
            patch.object(serve, "T", side_effect=lambda k, **kw: k),
        ):
            self.assertEqual(self.server_notice().split(), ["serve.listener.unresponsive", "serve.listener.backlog"])

    def test_list_and_status_exclude_stale_unbound_and_foreign_waiters(self):
        rid = self.binding["reviewId"]
        ledger.register(rid, self.review)
        store.handoff_submit(self.review, "synthetic unattended")
        for fields in ({"expiresAt": 0}, {"bindingId": None}, {"sessionId": "another-session"}):
            with self.subTest(fields=fields):
                self.fake_mark(os.getpid(), **{"expiresAt": time.time() + 30, **fields})
                row = serve.review_row(rid, {"dir": str(self.review)})
                self.assertTrue(row["unattended"])
                self.assertFalse(row["waiting"])
                with patch.object(serve, "probe", return_value=None), redirect_stdout(io.StringIO()) as status:
                    serve.status(self.review)
                self.assertEqual(json.loads(status.getvalue())["agent_waiting"], [])
        self.fake_mark(os.getpid(), expiresAt=time.time() + 30)
        self.assertTrue(serve.review_row(rid, {"dir": str(self.review)})["waiting"])

    def test_server_notice_names_limited_waiters_beside_a_listener(self):
        self.start_listener()
        waiter = self.spawn(self.wait_argv())  # takes only batches, e.g. one an old host process left behind
        self.wait_for_mark(waiter)
        with patch.object(serve, "T", side_effect=lambda key, **kw: f"{key} {kw.get('pids')}"):
            self.assertEqual(self.server_notice().splitlines()[-1], f"serve.listener.limitedAlongside {waiter.pid}")
        code, out = self.cli()
        self.assertEqual((code, out["limited"]), (10, [waiter.pid]), out)

    def test_server_notice_mentions_backlog_and_in_progress(self):
        store.handoff_submit(self.review, "synthetic backlog")
        command = self.printed_command()
        with patch.object(serve, "T", side_effect=lambda key, **kw: key):
            notice = self.server_notice()
        self.assertEqual(notice.split(), ["serve.listener.missing", "serve.listener.backlog"])
        store.handoff_claim(self.review, by="synthetic")
        unconfirmed_notice = self.server_notice()
        self.assertIn("notes.py", unconfirmed_notice)
        self.assertIn("confirm", unconfirmed_notice)
        with patch.object(serve, "T", side_effect=lambda key, **kw: key):
            self.assertEqual(self.server_notice().split(), ["serve.listener.receiptUnconfirmed"])
        wakeup.confirm_receipt(self.review, HARNESS, SESSION)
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

    # ---------- page and overview labels ----------
    def test_page_and_overview_name_the_listener_detail(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is required to execute viewer_template.html helpers")
        source = (SCRIPTS / "viewer_template.html").read_text(encoding="utf-8")
        messages = i18n.load_catalog("zh-CN")["messages"]
        program = "\n".join(
            [
                "const M=" + json.dumps(messages, ensure_ascii=False) + ";",
                "const uiLocale='zh-CN';",
                "const tMsg=(k,p={})=>String(M[k]??k).replace(/\\{(\\w+)\\}/g,(_,n)=>String(p[n]??''));",
                "const elements=new Map(); const $=id=>{if(!elements.has(id))elements.set(id,{textContent:'',"
                "title:'',className:'',classList:{classes:new Set(),contains(x){return this.classes.has(x)},"
                "toggle(x,f){if(f)this.classes.add(x);else this.classes.delete(x)},remove(x){this.classes.delete(x)}}});"
                "return elements.get(id)};",
                "const FILE=false, RID='3333333333333333'; let mode='server', srvOld=false, agentDelivery=null,"
                " receiver=null, hand=null, handDestination=null, handQueued=false;",
                "const handUserMessage=()=>'';",
                source[source.index("const DELIVERY_LABEL=") : source.index("let handMode=null;")],
                source[
                    source.index("function overviewReceiverText(row){") : source.index(
                        "function overviewTempStale(row){"
                    )
                ],
                """
            const out = {}, who = {harness: 'H', sessionId: 'S', adapter: 'wait'};
            const page = r => { receiver = r; renderReceiver(); const el = $('receiver');
              return {text: el.textContent, title: el.title, warn: el.className === 'warn'}; };
            out.exited = page({...who, state: 'idle', listener: 'exited'});
            out.idle = page({...who, state: 'idle'});
            out.waiting = page({...who, state: 'waiting', listener: 'stale'});
            mode = 'offline';
            out.offline = page({...who, state: 'idle', listener: 'exited'});
            mode = 'server';
            out.unconfirmed = page({...who, state: 'unconfirmed', recovery: 'confirm', listener: 'exited'});
            out.unavailable = page({...who, state: 'unavailable', recovery: 'ensure-wait', listener: 'exited'});
            out.desktopAck = page({harness: 'H', sessionId: 'S', adapter: 'codex-desktop', state: 'unconfirmed', recovery: 'event-ack'});
            out.desktopBind = page({harness: 'H', sessionId: 'S', adapter: 'codex-desktop', state: 'unavailable', recovery: 'event-bind'});
            const row = (r, adapter='wait') => overviewReceiverText({hook: false, agentDelivery: {adapter, state: 'bound', receiver: {...who, adapter, ...r}}});
            out.overviewStale = row({state: 'idle', listener: 'stale'});
            out.overviewIdle = row({state: 'idle'});
            out.overviewUnconfirmed = row({state: 'unconfirmed', recovery: 'confirm', listener: 'exited'});
            out.overviewUnavailable = row({state: 'unavailable', recovery: 'ensure-wait', listener: 'exited'});
            out.overviewDesktopAck = row({state: 'unconfirmed', recovery: 'event-ack'}, 'codex-desktop');
            out.overviewDesktopBind = row({state: 'unavailable', recovery: 'event-bind'}, 'codex-desktop');
            out.overviewDesktopEvent = row({state: 'event'}, 'codex-desktop');
            console.log(JSON.stringify(out));
            """,
            ]
        )
        probe = Path(self.temp.name) / "viewer_probe.js"
        probe.write_text(program, encoding="utf-8")
        run = subprocess.run([node, str(probe)], capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        idle, hint = messages["viewer.receiver.idle"], messages["viewer.receiver.idleHint"]
        self.assertTrue(out["exited"]["text"].endswith(f"{idle} · {messages['viewer.receiver.listener.exited']}"))
        self.assertIn(hint, out["exited"]["title"])
        self.assertTrue(out["idle"]["text"].endswith(idle))  # a clean stop names no reason
        self.assertIn(hint, out["idle"]["title"])
        self.assertTrue(
            out["waiting"]["text"].endswith(messages["viewer.receiver.waiting"])
        )  # only "Not waiting" gets one
        self.assertNotIn(hint, out["waiting"]["title"])
        self.assertNotIn(messages["viewer.receiver.listener.exited"], out["offline"]["text"])
        self.assertNotIn(hint, out["offline"]["title"])
        self.assertFalse(out["idle"]["warn"])
        self.assertFalse(out["waiting"]["warn"])
        self.assertTrue(out["overviewStale"].endswith(" · " + messages["viewer.receiver.listener.stale"]))
        self.assertNotIn(" · ", out["overviewIdle"])
        unconfirmed, unavailable = messages["viewer.receiver.unconfirmed"], messages["viewer.receiver.unavailable"]
        exited = messages["viewer.receiver.listener.exited"]
        self.assertTrue(out["unconfirmed"]["text"].endswith(f"{unconfirmed} · {exited}"))
        self.assertIn("notes.py confirm 33333333", out["unconfirmed"]["title"])
        self.assertNotIn("notes.py ensure-wait", out["unconfirmed"]["title"])
        self.assertTrue(out["unconfirmed"]["warn"])
        self.assertTrue(out["unavailable"]["text"].endswith(f"{unavailable} · {exited}"))
        self.assertIn("notes.py ensure-wait 33333333", out["unavailable"]["title"])
        self.assertNotIn("notes.py confirm", out["unavailable"]["title"])
        self.assertTrue(out["unavailable"]["warn"])
        self.assertTrue(out["desktopAck"]["text"].endswith(unconfirmed))
        self.assertIn("wakeup.py ack", out["desktopAck"]["title"])
        self.assertNotIn("notes.py", out["desktopAck"]["title"])
        self.assertTrue(out["desktopBind"]["text"].endswith(unavailable))
        self.assertIn("wakeup.py bind", out["desktopBind"]["title"])
        self.assertNotIn("notes.py", out["desktopBind"]["title"])
        event_mark = "经桌面事件"
        self.assertIn(event_mark, messages["viewer.overview.receiver.event"])
        self.assertIn(unconfirmed, out["overviewUnconfirmed"])
        self.assertIn(exited, out["overviewUnconfirmed"])
        self.assertNotIn(event_mark, out["overviewUnconfirmed"])
        self.assertIn(unavailable, out["overviewUnavailable"])
        self.assertIn(exited, out["overviewUnavailable"])
        self.assertIn(unconfirmed, out["overviewDesktopAck"])
        self.assertIn("wakeup.py ack", out["overviewDesktopAck"])
        self.assertNotIn(event_mark, out["overviewDesktopAck"])
        self.assertIn(unavailable, out["overviewDesktopBind"])
        self.assertIn("wakeup.py bind", out["overviewDesktopBind"])
        self.assertNotIn(event_mark, out["overviewDesktopBind"])
        self.assertIn(event_mark, out["overviewDesktopEvent"])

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
