"""Bound-session listener restore through real `notes.py wait` processes; synthetic reviews only."""

from __future__ import annotations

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

import ledger  # noqa: E402
import listener  # noqa: E402
import notes_store as store  # noqa: E402
import review_stop  # noqa: E402
import wakeup  # noqa: E402

sys.path.insert(0, str(ROOT))
import host_isolation  # noqa: E402

host_isolation.require_for_module(__name__)

HARNESS, SESSION = "Claude Code", "session-a"
_POSIX = os.name != "nt"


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

    def reap(self):
        for pid in self.live_pids(any_mark=True):
            with_kill(pid)
        for proc in self.procs:
            with_wait(proc)

    def ensure(self, **kwargs):
        return listener.ensure(self.review, HARNESS, SESSION, **kwargs)

    def marks(self):
        out = []
        for path in self.review.glob(ledger.WAIT_PREFIX + "*.json"):
            out.append(json.loads(path.read_text(encoding="utf-8")))
        return out

    def live_pids(self, any_mark=False):
        return [m["pid"] for m in self.marks() if ledger.pid_alive(m["pid"])]

    def settle(self, pid):
        deadline = time.monotonic() + 5
        while ledger.pid_alive(pid) and time.monotonic() < deadline:
            try:
                os.waitpid(pid, os.WNOHANG)  # reap a killed child so it stops looking alive
            except ChildProcessError:
                pass
            time.sleep(0.02)

    def restore(self):
        result = self.ensure()
        self.assertEqual(result["state"], "restored", result)
        return result

    def test_restore_after_sigkill_has_current_identity_and_is_single(self):
        first = self.restore()
        pid = first["pids"][0]
        mark = next(m for m in self.marks() if m["pid"] == pid)
        self.assertEqual(
            (mark["bindingId"], mark["harness"], mark["sessionId"]),
            (self.binding["bindingId"], HARNESS, SESSION),
        )
        os.kill(pid, signal.SIGKILL if _POSIX else signal.SIGTERM)
        self.settle(pid)
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "exited")
        second = self.restore()
        self.assertNotEqual(second["pids"][0], pid)
        self.assertEqual(len(self.live_pids()), 1)
        self.assertEqual(len([m for m in self.marks() if ledger.pid_alive(m["pid"])]), 1)

    def test_repeated_ensure_spawns_no_duplicate(self):
        pid = self.restore()["pids"][0]
        for _ in range(3):
            again = self.ensure()
            self.assertEqual(again["state"], "alive")
            self.assertEqual(again["pids"], [pid])
        self.assertEqual(self.live_pids(), [pid])

    def test_states_are_distinct(self):
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "missing")
        mark = ledger.wait_file(self.review, os.getpid())
        base = {"pid": os.getpid(), **wakeup.binding_identity(self.binding), "bindingId": self.binding["bindingId"]}
        mark.write_text(json.dumps({**base, "expiresAt": time.time() + 60}), encoding="utf-8")
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "alive")
        mark.write_text(json.dumps({**base, "expiresAt": time.time() - 1}), encoding="utf-8")
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "stale")
        mark.write_text(json.dumps(base), encoding="utf-8")  # no expiry: never alive
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "stale")
        mark.write_text(json.dumps({**base, "bindingId": "x", "expiresAt": time.time() + 60}), encoding="utf-8")
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "missing")
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        ledger.wait_file(self.review, dead.pid).write_text(
            json.dumps({**base, "pid": dead.pid, "expiresAt": time.time() + 60}), encoding="utf-8"
        )
        mark.unlink()
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "exited")
        listener.listener_state(self.review, self.binding, clean=True)
        self.assertFalse(ledger.wait_file(self.review, dead.pid).exists())

    def test_spawn_without_mark_is_unverified(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.procs.append(sleeper)
        with patch.object(listener, "_spawn", return_value=sleeper):
            result = self.ensure(timeout=0.3)
        self.assertEqual(result["state"], "launch-unverified")
        self.assertEqual(listener.listener_state(self.review, self.binding)[0], "missing")

    def test_spawn_failure_is_unsupported(self):
        with patch.object(listener, "_spawn", side_effect=OSError("no spawn")):
            self.assertEqual(self.ensure()["state"], "unsupported")

    def foreground(self):
        env = {k: v for k, v in os.environ.items() if k not in ("AE_HARNESS", "AE_SESSION_ID", "CODEX_THREAD_ID")}
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "notes.py"), "ensure-wait", str(self.review)]
            + ["--harness", HARNESS, "--session", SESSION],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.procs.append(proc)
        return proc

    def test_detached_restore_does_not_swallow_backlog(self):
        store.handoff_submit(self.review, "synthetic backlog")
        self.assertEqual(self.ensure()["state"], "backlog-pending")
        self.assertEqual(self.marks(), [])
        self.assertEqual(store.handoff_state(self.review, full=False).get("claimed", 0), 0)

    def test_foreground_restore_receives_backlog_then_new_submit_wakes_next_listener(self):
        store.handoff_submit(self.review, "synthetic backlog")
        out, err = self.foreground().communicate(timeout=20)
        self.assertIn("synthetic backlog", out)
        self.assertEqual(store.handoff_state(self.review, full=False).get("claimed"), 1)

    def test_new_submit_makes_foreground_wait_return(self):
        proc = self.foreground()
        deadline = time.monotonic() + 8
        while not self.live_pids() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.live_pids()), 1)
        self.assertEqual(self.ensure()["state"], "alive")  # a running foreground listener is not duplicated
        store.handoff_submit(self.review, "synthetic later")
        out, _ = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("synthetic later", out)

    def test_server_hook_reports_only_and_ignores_server_env(self):
        import io
        from contextlib import redirect_stderr

        import serve

        err = io.StringIO()
        with (
            patch.dict(os.environ, {"AE_HARNESS": "Other", "AE_SESSION_ID": "elsewhere"}),
            patch.object(listener, "_spawn") as spawn,
            redirect_stderr(err),
        ):
            serve._restore_listener(self.review)
        spawn.assert_not_called()  # a detached listener would claim later submissions into a log
        self.assertEqual(self.marks(), [])
        report = json.loads(err.getvalue())
        self.assertEqual(report["listener"], "missing")  # not binding-mismatch
        self.assertIn("ensure-wait", report["action"])

    def test_server_hook_is_silent_when_listener_alive(self):
        import io
        from contextlib import redirect_stderr

        import serve

        self.restore()
        err = io.StringIO()
        with redirect_stderr(err):
            serve._restore_listener(self.review)
        self.assertEqual(err.getvalue(), "")

    def test_inspect_only_does_not_spawn(self):
        with patch.object(listener, "_spawn") as spawn:
            self.assertEqual(self.ensure(spawn=False)["state"], "missing")
        spawn.assert_not_called()

    def test_in_progress_batch_is_not_preempted(self):
        store.handoff_submit(self.review, "synthetic claimed")
        store.handoff_claim(self.review, by="synthetic")
        result = self.ensure()
        self.assertEqual(result["state"], "in-progress")
        self.assertEqual(self.marks(), [])

    def test_mismatched_or_absent_binding_is_not_taken_over(self):
        other = listener.ensure(self.review, HARNESS, "another-session")
        self.assertEqual(other["state"], "binding-mismatch")
        self.assertEqual(self.marks(), [])
        (self.review / wakeup.BINDING_FILE).unlink()
        self.assertEqual(self.ensure()["state"], "unbound")
        self.assertEqual(self.marks(), [])

    def test_explicit_stop_keeps_stopped_and_start_resumes(self):
        review_stop.start(self.review)
        self.restore()
        with patch.object(review_stop, "accepts_work", return_value=False):
            self.assertEqual(self.ensure()["state"], "stopped")
        stop_file = self.review / review_stop.STATE_FILE
        state = review_stop._read(self.review)
        state["state"] = "stopped"
        stop_file.write_text(json.dumps(state), encoding="utf-8")
        for pid in self.live_pids():
            with_kill(pid)
            self.settle(pid)
        self.assertEqual(self.ensure()["state"], "stopped")
        self.assertEqual(self.live_pids(), [])
        review_stop.start(self.review)
        self.assertEqual(self.ensure()["state"], "restored")

    def test_cli_exit_codes(self):
        env = {k: v for k, v in os.environ.items() if k not in ("AE_HARNESS", "AE_SESSION_ID", "CODEX_THREAD_ID")}
        run = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "ensure-wait", str(self.review), "--detach"]
            + ["--harness", "Claude Code", "--session", "other"],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(json.loads(run.stdout)["state"], "binding-mismatch")
        run = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "ensure-wait", str(self.review), "--detach"]
            + ["--harness", HARNESS, "--session", SESSION],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["state"], "restored")


def with_kill(pid):
    try:
        os.kill(pid, signal.SIGKILL if _POSIX else signal.SIGTERM)
    except OSError:
        pass


def with_wait(proc):
    with_kill(proc.pid)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


if __name__ == "__main__":
    unittest.main()
