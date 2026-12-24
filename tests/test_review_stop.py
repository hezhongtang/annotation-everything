"""Review-scoped stop lifecycle through real CLI, process and HTTP boundaries."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import contextlib
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import struct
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
import analysis_store
import fsutil

os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")  # 测试不碰用户真实的审阅台账

import ledger
import review_save
import review_stop
import serve
import shutil
import wakeup

sys.path.insert(0, str(ROOT))
import host_isolation

host_isolation.require_for_module(__name__)

THREAD = "11111111-1111-4111-8111-111111111111"
_HAS_UNIX_DESKTOP_IPC = os.name != "nt" and hasattr(socket, "AF_UNIX") and hasattr(os, "getuid")


class Desktop:
    def __init__(self, path):
        self.path = path
        self.requests = []
        self.cancelled = []
        self.turns = {}
        self.cancel_mode = "confirm"
        self.cancel_hold = None
        self.owner_hold = None
        self.rejected_turns = set()
        self.start_hold = None
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(path))
        path.chmod(0o600)
        self.listener.listen()
        self.listener.settimeout(0.1)
        self.stopped = threading.Event()
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def run(self):
        while not self.stopped.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            with client:

                def exact(count):
                    data = b""
                    while len(data) < count:
                        part = client.recv(count - len(data))
                        if not part:
                            return None
                        data += part
                    return data

                while True:
                    head = exact(4)
                    if not head:
                        break
                    request = json.loads(exact(struct.unpack("<I", head)[0]))
                    self.requests.append(request)
                    method = request["method"]
                    result = {"clientId": "fixture"} if method == "initialize" else {}
                    if method == "thread-owner-discovery" and self.owner_hold is not None:
                        self.owner_hold.wait(3)
                    if method == "thread-follower-start-turn":
                        if self.start_hold is not None:
                            self.start_hold.wait(3)
                        message_id = request["params"]["turnStart"]["request"]["clientUserMessageId"]
                        turn_id = "turn-" + message_id
                        self.turns[message_id] = turn_id
                        result = {"result": {"turn": {"id": turn_id, "status": "inProgress"}}}
                    elif method == "thread-follower-cancel-turn":
                        turn_id = request["params"]["turnId"]
                        self.cancelled.append(request["params"])
                        if self.cancel_hold is not None:
                            self.cancel_hold.wait(3)
                        if self.cancel_mode == "accept":
                            result = {"accepted": True}
                        elif self.cancel_mode == "timeout":
                            time.sleep(0.5)
                            continue
                        else:
                            result = {"result": {"turn": {"id": turn_id, "status": "cancelled"}}}
                    rejected = method == "thread-follower-cancel-turn" and (
                        self.cancel_mode == "reject" or request["params"]["turnId"] in self.rejected_turns
                    )
                    reply = {
                        "type": "response",
                        "requestId": request["requestId"],
                        "resultType": "error" if rejected else "success",
                        "error": "cancel-rejected" if rejected else None,
                        "result": result,
                        "handledByClientId": "owner",
                    }
                    raw = json.dumps(reply).encode()
                    try:
                        client.sendall(struct.pack("<I", len(raw)) + raw)
                    except ConnectionError:
                        break

    def close(self):
        self.stopped.set()
        self.worker.join(2)
        self.listener.close()


class ReviewStopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-stop-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        home_dir = str(self.root / "home")
        self.env_patch = patch.dict(
            os.environ,
            {
                "AE_HOME": str(self.root / "ledger"),
                "HOME": home_dir,
                "USERPROFILE": home_dir,
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("CODEX_THREAD_ID", "AE_HARNESS", "AE_SESSION_ID", "AE_LOCALE")
        }
        self.env.update(
            AE_HOME=str(self.root / "ledger"), HOME=home_dir, USERPROFILE=home_dir, PYTHONDONTWRITEBYTECODE="1"
        )
        self.processes = []
        self.addCleanup(self.stop_processes)

    def stop_processes(self):
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def review(self, name, rid):
        directory = self.root / name
        directory.mkdir(mode=0o700)
        (directory / "review.json").write_text(
            json.dumps({"reviewId": rid, "reviewDir": str(directory)}), encoding="utf-8"
        )
        (directory / "index.html").write_text("<!doctype html><title>Synthetic review</title>", encoding="utf-8")
        ledger.register(rid, directory)
        return directory

    def cli(self, script, *args, timeout=15):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / script), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def start_server(self, directory, on_handoff=None, *, program=None, args=()):
        command = (
            [sys.executable, "-c", program, str(SCRIPTS), str(directory), *map(str, args)]
            if program
            else [sys.executable, str(SCRIPTS / "serve.py"), str(directory), "--no-open"]
        )
        if on_handoff:
            command += ["--on-handoff", on_handoff]
        process = subprocess.Popen(
            command, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self.processes.append(process)
        deadline = time.monotonic() + 8
        health = None
        while time.monotonic() < deadline:
            info = serve.read_status(directory)
            if info and info.get("pid") == process.pid:
                health = serve.probe(info["port"], timeout=0.2)
                if health and health.get("reviewId"):
                    return info, health
            if process.poll() is not None:
                self.fail(f"server exited early: {process.returncode}")
            time.sleep(0.03)
        self.fail(f"server did not become ready: {health}")

    def request(self, info, method, path, body=None, rid=None, extra_headers=None, timeout=3):
        port = info["port"]
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "Content-Type": "application/json",
        }
        if rid:
            headers["X-AE-Review"] = rid
        status, response_headers, raw = serve._req(
            port, method, path, {**headers, **(extra_headers or {})}, body, timeout=timeout
        )
        return status, response_headers, json.loads(raw)

    def wait_until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.02)
        return predicate()

    def bind_desktop(self, directory, desktop):
        result = self.cli(
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "codex-desktop",
            "--thread",
            THREAD,
            "--socket",
            str(desktop.path),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def deliver_analysis(self, directory, focus):
        _, seq = analysis_store.start_question(directory, focus, by="fixture")
        return wakeup.deliver(directory, "analysis", seq)

    def test_delete_consumes_optional_body_before_next_keep_alive_write(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        headers = {"Origin": f"http://127.0.0.1:{info['port']}", "X-AE-Review": rid}
        connection = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=3)
        self.addCleanup(connection.close)

        for body, extra_headers in (
            (b"{}", {"Content-Type": "application/json"}),
            (None, {}),
            (None, {"Content-Length": "0"}),
        ):
            with self.subTest(body=body, headers=extra_headers):
                code, _, created = self.request(
                    info, "POST", "/api/notes", {"page": 1, "text": "synthetic deletion"}, rid
                )
                self.assertEqual(code, 201, created)
                note_id = created["note"]["id"]
                connection.request("DELETE", "/api/notes/" + note_id, body=body, headers={**headers, **extra_headers})
                response = connection.getresponse()
                raw = response.read()
                self.assertEqual(response.status, 200, raw)
                self.assertNotIn(note_id, [n["id"] for n in json.loads(raw)["doc"]["notes"]])
                socket_after_delete = connection.sock
                self.assertIsNotNone(socket_after_delete)

                connection.request(
                    "POST",
                    "/api/notes",
                    body=json.dumps({"page": 1, "text": "saved after delete"}),
                    headers={**headers, "Content-Type": "application/json"},
                )
                response = connection.getresponse()
                raw = response.read()
                self.assertEqual(response.status, 201, raw)
                self.assertEqual(json.loads(raw)["note"]["text"], "saved after delete")
                self.assertIs(connection.sock, socket_after_delete)

    def test_overview_stops_an_archived_review_only_in_the_selected_scope(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        (self.root / "workspace").mkdir()
        host = self.review("workspace/host", host_rid)
        target = self.review("remote", target_rid)
        host_info, _ = self.start_server(host)
        target_info, _ = self.start_server(target)
        code, _, result = self.request(
            host_info, "POST", "/api/overview/archive", {"reviewId": target_rid, "archived": True}, host_rid
        )
        self.assertEqual((code, result.get("archived")), (200, True), result)

        def request_stop(scope):
            return self.request(
                host_info, "POST", "/api/overview/stop", {"reviewId": target_rid, "scope": scope}, host_rid
            )

        code, _, result = request_stop("workspace")
        self.assertEqual((code, result.get("code")), (404, "overview-review-out-of-scope"), result)
        self.assertEqual(serve.probe(target_info["port"]).get("reviewId"), target_rid)

        code, _, result = request_stop("all")
        self.assertEqual((code, result.get("reviewId"), result.get("state")), (200, target_rid, "stopped"), result)
        self.assertIsNone(serve.probe(target_info["port"]))
        self.assertEqual(serve.probe(host_info["port"]).get("reviewId"), host_rid)
        self.assertEqual(ledger.get(target_rid)["port"], target_info["port"])
        code, _, data = self.request(host_info, "GET", "/api/overview?scope=all", rid=host_rid)
        row = next(row for row in data["reviews"] if row["reviewId"] == target_rid)
        self.assertEqual(
            (code, row["state"], row["archived"], row["stop"]["state"]), (200, "stopped", True, "stopped"), row
        )
        code, _, duplicate = request_stop("all")
        self.assertEqual((code, duplicate["stop"]["stopId"]), (200, result["stop"]["stopId"]))

    def test_overview_workspace_excludes_nested_reviews_in_a_different_workspace(self):
        for git_workspace, host_rid, target_rid in ((False, "1a" * 8, "2b" * 8), (True, "3c" * 8, "4d" * 8)):
            with self.subTest(git_workspace=git_workspace):
                workspace = self.root / f"workspace-{git_workspace}"
                nested = workspace / "nested"
                nested.mkdir(parents=True)
                if git_workspace:
                    (workspace / ".git").mkdir()
                    (nested / ".git").mkdir()
                host = self.review(workspace.relative_to(self.root) / "host", host_rid)
                target = self.review(nested.relative_to(self.root) / "target", target_rid)
                host_info, _ = self.start_server(host)
                target_info, _ = self.start_server(target)
                code, _, overview = self.request(host_info, "GET", "/api/overview?scope=workspace", rid=host_rid)
                self.assertEqual((code, [row["reviewId"] for row in overview["reviews"]]), (200, [host_rid]))
                code, _, stop = self.request(
                    host_info, "POST", "/api/overview/stop", {"reviewId": target_rid, "scope": "workspace"}, host_rid
                )
                self.assertEqual((code, stop.get("code")), (404, "overview-review-out-of-scope"), stop)
                self.assertEqual(serve.probe(target_info["port"])["reviewId"], target_rid)
                code, _, stop = self.request(
                    host_info, "POST", "/api/overview/stop", {"reviewId": target_rid, "scope": "all"}, host_rid
                )
                self.assertEqual((code, stop.get("reviewId"), stop.get("state")), (200, target_rid, "stopped"), stop)

    def test_overview_keeps_the_target_running_until_its_page_confirms_save(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        host_info, _ = self.start_server(host)
        target_info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}

        def page_save(**fields):
            return self.request(target_info, "POST", "/api/server/save-protection", {**page, **fields}, target_rid)

        code, _, result = page_save()
        self.assertEqual((code, result.get("request")), (200, None), result)

        def begin_stop():
            results = []
            thread = threading.Thread(
                target=lambda: results.append(
                    self.request(
                        host_info,
                        "POST",
                        "/api/overview/stop",
                        {"reviewId": target_rid, "scope": "workspace"},
                        host_rid,
                        timeout=12,
                    )
                )
            )
            thread.start()
            self.addCleanup(thread.join, 12)
            requests = []

            def challenged():
                response = page_save()[2].get("request")
                if response:
                    requests.append(response)
                return bool(response)

            self.assertTrue(self.wait_until(challenged))
            self.assertTrue(thread.is_alive())
            return thread, results, requests[0]

        first_thread, first_results, first = begin_stop()
        self.assertEqual(page_save(**{**first, "token": "0" * 32}, saved=True)[0], 409)
        code, _, duplicate = self.request(
            host_info, "POST", "/api/overview/stop", {"reviewId": target_rid, "scope": "workspace"}, host_rid
        )
        self.assertEqual(
            (code, duplicate["state"], duplicate["stop"]["stopId"]), (200, "stopping", first["stopId"]), duplicate
        )
        code, _, duplicate = self.request(
            target_info, "POST", "/api/server/stop", {"waitForExit": True, "timeout": 0.1}, target_rid
        )
        self.assertEqual(
            (code, duplicate["state"], duplicate["stop"]["stopId"], duplicate["stop"]["attempts"]),
            (200, "stopping", first["stopId"], 1),
            duplicate,
        )
        code, _, status = self.request(host_info, "GET", "/api/overview?scope=workspace", rid=host_rid)
        row = next(row for row in status["reviews"] if row["reviewId"] == target_rid)
        self.assertEqual((code, row["stop"]["state"]), (200, "stopping"), row)
        self.assertEqual(page_save(**first, saved=False)[0], 200)
        first_thread.join(12)
        code, _, result = first_results[0]
        self.assertEqual(
            (code, result["state"], result["stop"]["components"]["save"]["error"]),
            (200, "incomplete", "save-protection-failed"),
            result,
        )
        self.assertEqual(serve.probe(target_info["port"]).get("reviewId"), target_rid)

        # A new document can acknowledge the older registration's shared browser storage.
        page = {**page, "pageId": "5e" * 16}
        self.assertEqual(page_save()[0], 200)
        second_thread, second_results, second = begin_stop()
        self.assertEqual(second["stopId"], first["stopId"])
        self.assertNotEqual(second["token"], first["token"])
        self.assertEqual(page_save(**first, saved=True)[0], 409)
        code, _, note = self.request(
            target_info,
            "POST",
            "/api/notes",
            {"page": 1, "text": "synthetic recovered annotation"},
            target_rid,
            {"X-AE-Save-Token": second["token"], "X-AE-Page": page["pageId"]},
        )
        self.assertEqual(code, 201, note)
        save_headers = {
            "Origin": f"http://127.0.0.1:{target_info['port']}",
            "Content-Type": "application/json",
            "X-AE-Review": target_rid,
            "X-AE-Save-Token": second["token"],
            "X-AE-Page": page["pageId"],
        }
        code, _, discarded = self.request(
            target_info,
            "POST",
            "/api/notes",
            {"page": 1, "text": "synthetic discarded annotation"},
            target_rid,
            save_headers,
        )
        self.assertEqual(code, 201, discarded)
        connection = http.client.HTTPConnection("127.0.0.1", target_info["port"], timeout=3)
        try:
            connection.request("DELETE", "/api/notes/" + discarded["note"]["id"], body=b"{}", headers=save_headers)
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200, raw)
            socket_after_delete = connection.sock
            self.assertIsNotNone(socket_after_delete)
            connection.request(
                "PATCH",
                "/api/notes/" + note["note"]["id"],
                body=json.dumps({"text": "synthetic saved after delete"}),
                headers=save_headers,
            )
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200, raw)
            self.assertEqual(json.loads(raw)["note"]["text"], "synthetic saved after delete")
            self.assertIs(connection.sock, socket_after_delete)
        finally:
            connection.close()
        code, _, blocked = self.request(target_info, "POST", "/api/handoff", {}, target_rid)
        self.assertEqual((code, blocked.get("code")), (409, "review-stopped"), blocked)
        self.assertEqual(page_save(**second, saved=True)[0], 200)
        second_thread.join(12)
        code, _, result = second_results[0]
        self.assertEqual((code, result["state"]), (200, "stopped"), result)
        self.assertIsNone(serve.probe(target_info["port"]))
        new_info, _ = self.start_server(target)
        code, _, doc = self.request(new_info, "GET", "/api/notes", rid=target_rid)
        self.assertEqual((code, [n["text"] for n in doc["notes"]]), (200, ["synthetic saved after delete"]))

    def test_overview_refuses_an_unverified_or_incompatible_target_service(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        host_info, _ = self.start_server(host)
        program = (
            "import sys;sys.path.insert(0,sys.argv[1]);"
            "import serve;serve.FEATURES.remove('stop-save-protection');"
            "raise SystemExit(serve.main([sys.argv[2],'--no-open']))"
        )
        target_info, _ = self.start_server(target, program=program)

        def request_stop():
            code, _, result = self.request(
                host_info, "POST", "/api/overview/stop", {"reviewId": target_rid, "scope": "workspace"}, host_rid
            )
            self.assertEqual((code, result["state"]), (200, "incomplete"), result)
            self.assertEqual(serve.probe(host_info["port"]).get("reviewId"), host_rid)
            self.assertEqual(serve.probe(target_info["port"]).get("reviewId"), target_rid)
            return result["stop"]["components"]["http"]["error"]

        self.assertEqual(request_stop(), "upgrade-required")
        status_path = ledger.status_file(target)
        original = status_path.read_bytes()
        try:
            status_path.write_text(json.dumps(host_info), encoding="utf-8")
            self.assertEqual(request_stop(), "http-status-unconfirmed")
        finally:
            status_path.write_bytes(original)

    def test_stop_cannot_assume_a_registered_page_saved_after_service_restart(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        code, _, _ = self.request(info, "POST", "/api/server/save-protection", page, rid)
        self.assertEqual(code, 200)
        self.processes[-1].terminate()
        self.processes[-1].wait(timeout=5)
        restarted, _ = self.start_server(target)
        stop = self.cli("serve.py", "stop", rid, "--timeout", ".3")
        result = json.loads(stop.stdout)
        self.assertEqual(
            (stop.returncode, result["state"], result["components"]["save"]["error"]),
            (1, "incomplete", "save-protection-unconfirmed"),
            result,
        )
        self.assertEqual(serve.probe(restarted["port"]).get("reviewId"), rid)

    def save_request(self, info, page, rid):
        """What the service answers a registered page: the save request waiting for it, if any."""
        return self.request(info, "POST", "/api/server/save-protection", page, rid)[2].get("request")

    def save_receipt(self, info, page, request, rid, saved=True):
        return self.request(info, "POST", "/api/server/save-protection", {**page, **request, "saved": saved}, rid)

    def stop_with_page_receipt(self, info, page, rid, stop, *, saved=True, after_receipt=None):
        """Run a stop entry while the registered page answers its save request like an open tab."""
        requests = []

        def challenged():
            try:
                request = self.save_request(info, page, rid)
            except OSError:
                return False  # The service already exited.
            if request:
                requests.append(request)
            return bool(request)

        with ThreadPoolExecutor(max_workers=1) as executor:
            stopping = executor.submit(stop)
            self.assertTrue(self.wait_until(challenged), "the registered page did not receive a save request")
            receipt = self.save_receipt(info, page, requests[0], rid, saved=saved)
            self.assertEqual(receipt[0], 200, receipt[2])
            if after_receipt is not None:
                after_receipt()
            return stopping.result(timeout=15)

    def assert_save_unconfirmed(self, stopped):
        """The stop could not confirm a registered browser storage and left the service running."""
        result = json.loads(stopped.stdout)
        self.assertEqual(
            (stopped.returncode, result["state"], result["components"]["save"]["error"]),
            (1, "incomplete", "save-protection-unconfirmed"),
            stopped.stdout + stopped.stderr,
        )
        return result

    def start_with_holding_hook(self, rid, name):
        """A review whose running hook keeps a stop open after save protection while HTTP still serves."""
        directory = self.review(name, rid)
        pid_file, release = self.root / "hook.pid", self.root / "release-hook"
        hook = self.root / "hook.py"
        hook.write_text(
            "import os,time\nfrom pathlib import Path\n"
            f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
            "deadline=time.monotonic()+8\n"
            f"while not Path({str(release)!r}).exists() and time.monotonic()<deadline: time.sleep(.02)\n",
            encoding="utf-8",
        )
        info, _ = self.start_server(directory, fsutil.join_cli([sys.executable, str(hook)]))
        self.assertEqual(self.request(info, "POST", "/api/handoff", {"message": "hold the stop"}, rid)[0], 200)
        self.assertTrue(self.wait_until(pid_file.exists), "hook did not start")
        return directory, info, release

    def wait_save_protected(self, info, rid):
        def protected():
            return (
                self.request(info, "GET", "/api/server/stop", rid=rid)[2]["stop"]["components"]["save"]["state"]
                == "stopped"
            )

        self.assertTrue(self.wait_until(protected), "save protection did not finish")

    def test_restart_releases_the_pages_a_completed_stop_confirmed(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)

        # Browser A registers without editing and stops the review normally; the service exits.
        first = self.stop_with_page_receipt(info, page, rid, lambda: self.cli("serve.py", "stop", str(target)))
        first_result = json.loads(first.stdout)
        self.assertEqual(
            (first.returncode, first_result["state"], first_result["components"]["save"]["state"]),
            (0, "stopped", "stopped"),
            first.stdout + first.stderr,
        )
        self.assertIsNotNone(self.processes[0].wait(timeout=5))

        # The same review restarts at the same address. No page is opened before stopping again.
        restarted, _ = self.start_server(target)
        self.assertEqual(restarted["port"], info["port"])
        second = self.cli("serve.py", "stop", str(target), "--timeout", "3")
        second_result = json.loads(second.stdout)
        self.assertEqual(
            (
                second.returncode,
                second_result["state"],
                second_result["components"]["save"]["state"],
                second_result["components"]["http"]["state"],
            ),
            (0, "stopped", "stopped", "stopped"),
            second.stdout + second.stderr,
        )
        self.assertIsNone(serve.probe(restarted["port"]))
        self.assertIsNotNone(self.processes[-1].wait(timeout=5))

        repeated = self.cli("serve.py", "stop", str(target), "--timeout", "3")
        self.assertEqual((repeated.returncode, json.loads(repeated.stdout)["stopId"]), (0, second_result["stopId"]))

    def test_overview_stops_a_restarted_review_without_its_earlier_page(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        host_info, _ = self.start_server(host)
        target_info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(target_info, "POST", "/api/server/save-protection", page, target_rid)[0], 200)
        body = {"reviewId": target_rid, "scope": "workspace"}

        def stop_from_overview():
            return self.request(host_info, "POST", "/api/overview/stop", body, host_rid, timeout=12)[2]

        # The first stop ends with the page's receipt; the page closes after the target service exits.
        first = self.stop_with_page_receipt(target_info, page, target_rid, stop_from_overview)
        self.assertEqual((first["state"], first["stop"]["components"]["save"]["state"]), ("stopped", "stopped"), first)
        self.assertIsNone(serve.probe(target_info["port"]))

        # Another browser opens the same address and stops from the overview without editing.
        restarted, _ = self.start_server(target)
        self.assertEqual(restarted["port"], target_info["port"])
        other = {"pageId": "5e" * 16, "clientId": "6f" * 16}
        code, _, registered = self.request(restarted, "POST", "/api/server/save-protection", other, target_rid)
        self.assertEqual((code, registered.get("request")), (200, None), registered)
        second = self.stop_with_page_receipt(restarted, other, target_rid, stop_from_overview)
        self.assertEqual(
            (second["state"], second["stop"]["components"]["save"]["state"]), ("stopped", "stopped"), second
        )
        self.assertIsNone(serve.probe(restarted["port"]))
        self.assertEqual(serve.probe(host_info["port"]).get("reviewId"), host_rid)

    def test_overview_stops_a_restarted_review_when_no_page_is_open(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        host_info, _ = self.start_server(host)
        target_info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(target_info, "POST", "/api/server/save-protection", page, target_rid)[0], 200)
        body = {"reviewId": target_rid, "scope": "workspace"}

        def stop_from_overview():
            return self.request(host_info, "POST", "/api/overview/stop", body, host_rid, timeout=12)[2]

        # Browser A confirms the save and the target service exits before that page can disconnect.
        first = self.stop_with_page_receipt(target_info, page, target_rid, stop_from_overview)
        self.assertEqual((first["state"], first["stop"]["components"]["save"]["state"]), ("stopped", "stopped"), first)
        self.assertIsNone(serve.probe(target_info["port"]))

        # The same address comes back with no page open. The overview can stop it.
        restarted, _ = self.start_server(target)
        self.assertEqual(restarted["port"], target_info["port"])
        second = stop_from_overview()
        self.assertEqual(
            (
                second["state"],
                second["stop"]["components"]["save"]["state"],
                second["stop"]["components"]["http"]["state"],
            ),
            ("stopped", "stopped", "stopped"),
            second,
        )
        self.assertIsNone(serve.probe(restarted["port"]))
        self.assertEqual(serve.probe(host_info["port"]).get("reviewId"), host_rid)
        self.assertEqual(ledger.get(target_rid)["port"], target_info["port"])

    def test_page_still_open_after_the_restart_is_asked_to_save_again(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        save_path = "/api/server/save-protection"
        self.assertEqual(self.request(info, "POST", save_path, page, rid)[0], 200)
        first = self.stop_with_page_receipt(info, page, rid, lambda: self.cli("serve.py", "stop", str(target)))
        self.assertEqual((first.returncode, json.loads(first.stdout)["state"]), (0, "stopped"), first.stdout)
        self.processes[0].wait(timeout=5)

        restarted, _ = self.start_server(target)
        # The tab stayed open across the restart: its periodic registration reaches the new service.
        code, _, reply = self.request(restarted, "POST", save_path, page, rid)
        self.assertEqual((code, reply.get("request")), (200, None), reply)
        self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(target), "--timeout", ".5"))
        self.assertEqual(self.request(restarted, "GET", "/api/health")[0], 200)
        final = self.stop_with_page_receipt(
            restarted, page, rid, lambda: self.cli("serve.py", "stop", str(target), "--timeout", "3")
        )
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)

    def test_page_registered_after_the_save_protection_still_owes_its_receipt(self):
        rid = "b0" * 8
        directory, info, release = self.start_with_holding_hook(rid, "late-page")
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        late = {"pageId": "5e" * 16, "clientId": "6f" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)

        def register_late_page():
            # The hook keeps HTTP serving after save protection passed, so another page can register.
            self.wait_save_protected(info, rid)
            code, _, reply = self.request(info, "POST", "/api/server/save-protection", late, rid)
            self.assertEqual((code, reply.get("request")), (200, None), reply)
            release.write_text("release", encoding="utf-8")

        first = self.stop_with_page_receipt(
            info,
            page,
            rid,
            lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "5"),
            after_receipt=register_late_page,
        )
        self.assertEqual((first.returncode, json.loads(first.stdout)["state"]), (0, "stopped"), first.stdout)
        self.processes[-1].wait(timeout=5)

        restarted, _ = self.start_server(directory)
        self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(directory), "--timeout", ".5"))
        # Only the late page answers: the page the finished stop confirmed is no longer waited for.
        final = self.stop_with_page_receipt(
            restarted, late, rid, lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "3")
        )
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)

    def test_changes_queued_while_the_save_request_is_open_ask_that_storage_again(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        other = {"pageId": "5e" * 16, "clientId": "6f" * 16}
        for registered in (page, other):
            self.assertEqual(self.request(info, "POST", "/api/server/save-protection", registered, rid)[0], 200)

        with ThreadPoolExecutor(max_workers=1) as executor:
            stopping = executor.submit(lambda: self.cli("serve.py", "stop", str(target), "--timeout", "5"))
            self.assertTrue(self.wait_until(lambda: self.save_request(info, page, rid)), "page was not challenged")
            request = self.save_request(info, page, rid)
            self.assertEqual(self.save_receipt(info, page, request, rid)[0], 200)
            # The tab queues another change and tells the service before the other storage confirms.
            code, _, notice = self.request(info, "POST", "/api/server/save-protection", {**page, "changed": True}, rid)
            self.assertEqual((code, notice.get("request")), (200, request), notice)
            self.assertEqual(self.save_receipt(info, other, self.save_request(info, other, rid), rid)[0], 200)
            self.assertTrue(stopping.running(), "the stop finished although a storage reported new changes")
            self.assertEqual(self.save_request(info, page, rid), request)
            self.assertEqual(self.save_receipt(info, page, request, rid)[0], 200)
            stopped = stopping.result(timeout=15)
        self.assertEqual((stopped.returncode, json.loads(stopped.stdout)["state"]), (0, "stopped"), stopped.stdout)

    def test_changes_reported_after_save_protection_keep_the_page_registered(self):
        rid = "b0" * 8
        directory, info, release = self.start_with_holding_hook(rid, "queued-after-receipt")
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)

        def queue_another_change():
            # The page has confirmed, then queues a change the stopped review cannot accept yet.
            self.wait_save_protected(info, rid)
            code, _, notice = self.request(info, "POST", "/api/server/save-protection", {**page, "changed": True}, rid)
            self.assertEqual((code, notice.get("request")), (200, None), notice)
            release.write_text("release", encoding="utf-8")

        first = self.stop_with_page_receipt(
            info,
            page,
            rid,
            lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "5"),
            after_receipt=queue_another_change,
        )
        self.assertEqual((first.returncode, json.loads(first.stdout)["state"]), (0, "stopped"), first.stdout)
        self.processes[-1].wait(timeout=5)

        restarted, _ = self.start_server(directory)
        self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(directory), "--timeout", ".5"))
        final = self.stop_with_page_receipt(
            restarted, page, rid, lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "3")
        )
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)

    def test_page_registering_again_after_its_receipt_is_not_covered_by_it(self):
        rid = "b0" * 8
        directory, info, release = self.start_with_holding_hook(rid, "reopened-page")
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        save_path = "/api/server/save-protection"
        self.assertEqual(self.request(info, "POST", save_path, page, rid)[0], 200)

        def close_and_open_again():
            self.wait_save_protected(info, rid)
            self.assertEqual(self.request(info, "POST", save_path, {**page, "closing": True}, rid)[0], 200)
            code, _, again = self.request(info, "POST", save_path, page, rid)
            self.assertEqual((code, again.get("request")), (200, None), again)
            release.write_text("release", encoding="utf-8")

        first = self.stop_with_page_receipt(
            info,
            page,
            rid,
            lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "5"),
            after_receipt=close_and_open_again,
        )
        self.assertEqual((first.returncode, json.loads(first.stdout)["state"]), (0, "stopped"), first.stdout)
        self.processes[-1].wait(timeout=5)

        restarted, _ = self.start_server(directory)
        self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(directory), "--timeout", ".5"))
        final = self.stop_with_page_receipt(
            restarted, page, rid, lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "3")
        )
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)

    def test_one_tab_confirms_the_shared_storage_and_later_restarts_stay_stoppable(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        first = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        second = {"pageId": "5e" * 16, "clientId": "4d" * 16}
        for page in (first, second):
            self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)

        requests = []

        def first_tab_challenged():
            request = self.save_request(info, first, rid)
            if request:
                requests.append(request)
            return bool(request)

        with ThreadPoolExecutor(max_workers=1) as executor:
            stopping = executor.submit(lambda: self.cli("serve.py", "stop", str(target), "--timeout", "5"))
            self.assertTrue(self.wait_until(first_tab_challenged), "the shared storage was not challenged")
            self.assertEqual(self.save_receipt(info, first, requests[0], rid)[0], 200)
            # The other tab of the same browser storage is not asked again.
            self.assertIsNone(self.save_request(info, second, rid))
            stopped = stopping.result(timeout=15)
        self.assertEqual((stopped.returncode, json.loads(stopped.stdout)["state"]), (0, "stopped"), stopped.stdout)

        # Releasing the same finished stop again on a later restart changes nothing.
        for _ in range(2):
            self.processes[-1].wait(timeout=5)
            self.start_server(target)
            again = self.cli("serve.py", "stop", str(target), "--timeout", "3")
            self.assertEqual((again.returncode, json.loads(again.stdout)["state"]), (0, "stopped"), again.stdout)

    def test_one_browser_storage_cannot_confirm_for_another(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        other = {"pageId": "5e" * 16, "clientId": "6f" * 16}
        for registered in (page, other):
            self.assertEqual(self.request(info, "POST", "/api/server/save-protection", registered, rid)[0], 200)

        with ThreadPoolExecutor(max_workers=1) as executor:
            stopping = executor.submit(lambda: self.cli("serve.py", "stop", str(target), "--timeout", "2"))
            self.assertTrue(self.wait_until(lambda: self.save_request(info, page, rid)), "page was not challenged")
            self.assertEqual(self.save_receipt(info, page, self.save_request(info, page, rid), rid)[0], 200)
            incomplete = self.assert_save_unconfirmed(stopping.result(timeout=15))

            # The retry of the same stop asks both browser storages again.
            retry = executor.submit(lambda: self.cli("serve.py", "stop", str(target), "--timeout", "5"))
            for pending in (page, other):
                self.assertTrue(self.wait_until(lambda: self.save_request(info, pending, rid)))
                self.assertEqual(self.save_receipt(info, pending, self.save_request(info, pending, rid), rid)[0], 200)
            retried = retry.result(timeout=15)
        retried_result = json.loads(retried.stdout)
        self.assertEqual(
            (retried.returncode, retried_result["state"], retried_result["stopId"], retried_result["attempts"]),
            (0, "stopped", incomplete["stopId"], 2),
            retried.stdout,
        )

        restarted, _ = self.start_server(target)
        silent = self.cli("serve.py", "stop", str(target), "--timeout", "3")
        self.assertEqual((silent.returncode, json.loads(silent.stdout)["state"]), (0, "stopped"), silent.stdout)
        self.assertIsNone(serve.probe(restarted["port"]))

    def test_unconfirmed_stop_counts_the_storages_and_names_the_ones_never_reconnected(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        target_info, _ = self.start_server(target)
        stale = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        connected = {"pageId": "5e" * 16, "clientId": "6f" * 16}
        save_path = "/api/server/save-protection"
        self.assertEqual(self.request(target_info, "POST", save_path, stale, target_rid)[0], 200)
        # The service dies without a stop, so that page's registration outlives its browser.
        self.processes[0].kill()
        self.processes[0].wait(timeout=5)

        # One storage registered in the earlier run never came back; another is open but stays silent.
        restarted, _ = self.start_server(target)
        self.assertEqual(self.request(restarted, "POST", save_path, connected, target_rid)[0], 200)
        stopped = self.cli("serve.py", "stop", str(target), "--timeout", ".5")
        result = json.loads(stopped.stdout)
        save = result["components"]["save"]
        self.assertEqual(
            (stopped.returncode, result["state"], save["error"], save["unconfirmed"], save["unseen"]),
            (1, "incomplete", "save-protection-unconfirmed", 2, 1),
            stopped.stdout + stopped.stderr,
        )
        self.assertEqual([item["code"] for item in save["failures"]], ["save-protection-not-reconnected"])
        reported = json.dumps(result)
        for identifier in (*stale.values(), *connected.values(), f"http://127.0.0.1:{restarted['port']}"):
            self.assertNotIn(identifier, reported)

        expected = {
            "state": "incomplete",
            "error": "save-protection-unconfirmed",
            "causes": ["save-protection-not-reconnected"],
            "unconfirmed": 2,
            "unseen": 1,
            "active": 1,
            "silent": 0,
            "changed": 0,
            "clearable": 1,
        }
        code, _, status = self.request(restarted, "GET", "/api/server/stop", rid=target_rid)
        self.assertEqual((code, status["stop"]["components"]["save"]), (200, expected), status)
        host_info, _ = self.start_server(host)
        code, _, overview = self.request(host_info, "GET", "/api/overview?scope=workspace", rid=host_rid)
        row = next(row for row in overview["reviews"] if row["reviewId"] == target_rid)
        self.assertEqual((code, row["stop"]["components"]["save"]), (200, expected), row)

        # Without a live service nothing can answer: every registered storage counts as never reconnected.
        self.processes[-2].terminate()
        self.processes[-2].wait(timeout=5)
        offline = json.loads(self.cli("serve.py", "stop", str(target), "--timeout", ".5").stdout)
        self.assertEqual(
            (offline["components"]["save"]["unconfirmed"], offline["components"]["save"]["unseen"]), (2, 2), offline
        )

    def test_force_silent_requires_count_and_finishes_http(self):
        rid = "ab" * 8
        directory = self.review("silent-http", rid)
        program = (
            "import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
            "import serve,review_save;review_save.SILENCE_SECONDS=0.1;"
            "sys.exit(serve.serve(Path(sys.argv[2]),None,False,False))"
        )
        info, _ = self.start_server(directory, program=program)
        page = {"pageId": "33" * 16, "clientId": "44" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)
        cmd = ("serve.py", "stop", str(directory), "--timeout", "1")
        self.assertEqual(self.cli(*cmd, "--force-silent-saves", "1").returncode, 2)
        self.assert_save_unconfirmed(self.cli(*cmd))
        self.assertEqual(self.cli(*cmd, "--force-silent-saves", "2").returncode, 2)
        result = self.cli(*cmd, "--force-silent-saves", "1")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        state = json.loads(result.stdout)
        self.assertEqual(state["components"]["http"]["state"], "stopped")
        self.assertEqual(state["saveAcceptances"][-1]["accepted"], 1)
        self.assertTrue(state["saveAcceptances"][-1]["at"])
        self.processes[-1].wait(timeout=5)
        self.start_server(directory)
        self.assertFalse(review_save.registered_pages(directory, rid))

    def test_mixed_history_cleanup(self):
        rid = "ab" * 8
        directory = self.review("mixed", rid)
        review_save.BrowserSaves(directory).update(
            rid, "http://127.0.0.1:41001", {"pageId": "11" * 16, "clientId": "22" * 16}
        )
        info, _ = self.start_server(directory)
        page = {"pageId": "33" * 16, "clientId": "44" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)
        cmd = ("serve.py", "stop", str(directory), "--timeout", ".5")
        self.assert_save_unconfirmed(self.cli(*cmd))
        result = self.cli(*cmd, "--clear-unseen-saves", "1")
        self.assertEqual(result.returncode, 1, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertEqual(snapshot["components"]["save"]["unseen"], 0)
        self.assertEqual(snapshot["saveAcceptances"][-1]["accepted"], 1)
        self.assertEqual(list(review_save.registered_pages(directory, rid)), [page["pageId"]])
        self.assertEqual(self.cli(*cmd, "--force-silent-saves", "1").returncode, 2)

    def test_normal_flush_only_settles_the_latest_notice_from_that_page(self):
        rid = "ab" * 8
        directory = self.review("drained", rid)
        info, _ = self.start_server(directory)
        page = {"pageId": "11" * 16, "clientId": "22" * 16}

        def post(**notice):
            return self.request(info, "POST", "/api/server/save-protection", {**page, **notice}, rid)

        first = post(changed=True)[2]["changeToken"]
        latest = post(changed=True)[2]["changeToken"]
        self.assertEqual(post(drained=False)[0], 400)
        self.assertEqual(post(changed=True, drained=latest)[0], 400)
        self.assertEqual(post(pageOnly=True)[0], 400)
        self.assertEqual(post(drained=first)[0], 409)
        self.assertEqual(post(pageId="33" * 16, drained=latest)[0], 409)
        self.assertEqual(post()[0], 200)
        self.assertTrue(review_save._read(directory, rid).changed)
        self.assertEqual(post(drained=latest)[0], 200)
        self.assertEqual(post(drained=latest)[0], 409)
        # A private page can vanish without pagehide. No other page can reuse its in-memory client ID.
        self.processes[-1].terminate()
        self.processes[-1].wait(timeout=5)
        cmd = ("serve.py", "stop", str(directory))
        result = self.assert_save_unconfirmed(self.cli(*cmd))
        self.assertEqual(result["components"]["save"]["clearable"], 1)
        self.assertNotIn(latest, json.dumps(result))
        self.assertEqual(self.cli(*cmd, "--clear-unseen-saves", "1").returncode, 0)

    def test_sibling_cannot_confirm_page_only_writes_even_after_restart(self):
        rid = "ab" * 8
        directory = self.review("local-queue", rid)
        origin = "http://127.0.0.1:41001"
        page = {"pageId": "11" * 16, "clientId": "22" * 16}
        peer = {**page, "pageId": "33" * 16}
        saves = review_save.BrowserSaves(directory)
        saves.update(rid, origin, {**page, "changed": True, "pageOnly": True}, change_token="a" * 32)
        saves.update(rid, origin, {**page, "closing": True})
        saves = review_save.BrowserSaves(directory)
        saves.update(rid, origin, {**peer, "changed": True}, change_token="b" * 32)
        saves.update(rid, origin, {**peer, "drained": "b" * 32})
        self.assertEqual(saves.protect(rid, "stop", 0)["changed"], 1)
        with ThreadPoolExecutor() as pool:
            pending = pool.submit(saves.protect, rid, "stop", 3)
            self.assertTrue(self.wait_until(lambda: saves.update(rid, origin, peer)))
            request = saves.update(rid, origin, peer)
            with self.assertRaises(review_save.SaveConflict):
                saves.update(rid, origin, {**peer, **request, "saved": True})
            self.assertEqual(saves.update(rid, origin, page), request)
            saves.update(rid, origin, {**page, "changed": True}, change_token="c" * 32)
            with self.assertRaises(review_save.SaveConflict):
                saves.update(rid, origin, {**page, "drained": "a" * 32})
            saves.update(rid, origin, {**page, "drained": "c" * 32})
            self.assertFalse(pending.done(), "ordinary flush must not replace the stop receipt")
            saves.update(rid, origin, {**page, **request, "saved": True})
            self.assertIsNone(pending.result(timeout=4))
        self.assertTrue(review_save.is_settled_for(directory, rid, "stop"))

    def test_offline_history_cleanup_rechecks_groups_and_keeps_page_only_writes(self):
        rid = "ab" * 8
        directory = self.review("offline-mixed", rid)
        origin = "http://127.0.0.1:41001"
        clean = {"pageId": "11" * 16, "clientId": "22" * 16}
        dirty = {"pageId": "33" * 16, "clientId": "44" * 16}
        saves = review_save.BrowserSaves(directory)
        saves.update(rid, origin, clean)
        saves.update(rid, origin, {**dirty, "changed": True, "pageOnly": True})
        cmd = ("serve.py", "stop", str(directory))
        clear = (*cmd, "--clear-unseen-saves", "1")
        self.assertEqual(self.cli(*clear).returncode, 2)
        before = self.assert_save_unconfirmed(self.cli(*cmd))
        self.assertEqual(before["components"]["save"]["clearable"], 1)
        self.assertEqual(self.cli(*cmd, "--accept-unconfirmed-saves").returncode, 2)
        self.assertEqual(self.cli(*cmd, "--clear-unseen-saves", "2").returncode, 2)
        # Same count, different group. The first confirmation must only refresh the offer.
        path = directory / review_save.REGISTRY
        value = json.loads(path.read_text())
        value["pages"][clean["pageId"]][1] = "55" * 16
        path.write_text(json.dumps(value))
        refreshed = self.assert_save_unconfirmed(self.cli(*clear))
        self.assertNotIn("saveAcceptances", refreshed)
        self.assertEqual(len(review_save.registered_pages(directory, rid)), 2)
        result = self.assert_save_unconfirmed(self.cli(*clear))
        counts = result["components"]["save"]
        self.assertEqual(
            (counts["unconfirmed"], counts["unseen"], counts["changed"], counts["clearable"]), (1, 1, 1, 0)
        )
        self.assertEqual(result["saveAcceptances"][-1]["accepted"], 1)
        self.assertEqual(result["saveAcceptances"][-1]["kind"], "history")
        self.assertEqual(review_save._read(directory, rid).page_only, {dirty["pageId"]})
        self.assertEqual(list(review_save.registered_pages(directory, rid)), [dirty["pageId"]])
        self.assertNotIn("historyOffer", json.dumps(result))
        self.assertEqual(self.cli(*clear).returncode, 2)

    def test_legacy_stop_recounts_before_accepting(self):
        rid = "ab" * 8
        directory = self.review("legacy-stop", rid)
        saves = review_save.BrowserSaves(directory)
        saves.update(rid, "http://127.0.0.1:41001", {"pageId": "11" * 16, "clientId": "22" * 16})
        review_stop.begin(directory)
        review_stop.mark(directory, "save", "incomplete", "save-protection-unconfirmed")
        result = self.cli("serve.py", "stop", str(directory), "--accept-unconfirmed-saves")
        self.assertEqual(result.returncode, 1, result.stderr)
        save = json.loads(result.stdout)["components"]["save"]
        self.assertEqual((save["unconfirmed"], save["unseen"]), (1, 1))
        self.assertEqual(self.cli("serve.py", "stop", str(directory), "--accept-unconfirmed-saves").returncode, 0)

    def test_reviewer_accepts_on_a_retried_stop_the_storages_the_first_one_counted(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        stale = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", stale, rid)[0], 200)
        self.processes[0].kill()
        self.processes[0].wait(timeout=5)
        self.start_server(target)

        # The first stop only counts: nothing can answer for the storage of the terminated run.
        counted = self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(target), "--timeout", ".5"))
        self.assertEqual(counted["components"]["save"]["unconfirmed"], 1)

        accepted = self.cli("serve.py", "stop", str(target), "--timeout", "3", "--accept-unconfirmed-saves")
        result = json.loads(accepted.stdout)
        self.assertEqual((accepted.returncode, result["state"]), (0, "stopped"), accepted.stdout + accepted.stderr)
        save = result["components"]["save"]
        self.assertEqual((save["state"], save["accepted"], save["acceptedBy"]), ("stopped", 1, "reviewer"), result)
        self.assertNotIn("error", save)
        self.assertEqual(
            result["saveAcceptances"], [{"stopId": result["stopId"], "at": save["acceptedAt"], "accepted": 1}]
        )
        self.assertIsNotNone(self.processes[-1].wait(timeout=5))

        # Saying it again changes nothing.
        repeated = self.cli("serve.py", "stop", str(target), "--timeout", "3", "--accept-unconfirmed-saves")
        self.assertEqual((repeated.returncode, json.loads(repeated.stdout)), (0, result), repeated.stdout)

        # The record outlives the restart and carries counts only; the accepted registration does not.
        again, _ = self.start_server(target)
        code, _, status = self.request(again, "GET", "/api/server/stop", rid=rid)
        public = status["stop"]
        self.assertEqual((code, public["state"], public["components"]["save"]), (200, "active", {"state": "active"}))
        self.assertEqual(public["saveAcceptances"], result["saveAcceptances"], public)
        reported = json.dumps(public)
        for identifier in (*stale.values(), f"http://127.0.0.1:{again['port']}"):
            self.assertNotIn(identifier, reported)
        final = self.cli("serve.py", "stop", str(target), "--timeout", "3")
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)
        self.assertEqual(json.loads(final.stdout)["saveAcceptances"], result["saveAcceptances"])

    def test_accepting_unconfirmed_saves_needs_a_stop_that_counted_them(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)

        refused = self.cli("serve.py", "stop", str(target), "--timeout", "3", "--accept-unconfirmed-saves")

        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("尚未确认的浏览器存储数量", refused.stderr)
        self.assertEqual(serve.probe(info["port"]).get("reviewId"), rid)
        state = json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)
        self.assertEqual((state["state"], state["stopId"]), ("active", None), state)
        self.assertEqual(self.cli("serve.py", "stop", str(target)).returncode, 0)

    def test_overview_accepts_only_the_counted_unconfirmed_storages(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        host_info, _ = self.start_server(host)
        info, _ = self.start_server(target)
        stale = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", stale, target_rid)[0], 200)
        self.processes[-1].kill()
        self.processes[-1].wait(timeout=5)
        restarted, _ = self.start_server(target)
        counted = self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(target), "--timeout", ".5"))
        self.assertEqual(counted["components"]["save"]["unconfirmed"], 1)

        def overview_accept(count):
            return self.request(
                host_info,
                "POST",
                "/api/overview/stop",
                {"reviewId": target_rid, "scope": "workspace", "acceptUnconfirmedSaves": count},
                host_rid,
                timeout=15,
            )

        # A different number is not an acceptance, and the service stays up for a retry.
        code, _, mismatch = overview_accept(2)
        save = mismatch["stop"]["components"]["save"]
        self.assertEqual(
            (code, mismatch["state"], save.get("error"), save.get("unconfirmed"), mismatch["stop"]["saveAcceptances"]),
            (200, "incomplete", "save-protection-unconfirmed", 1, []),
            mismatch,
        )
        self.assertEqual(serve.probe(restarted["port"]).get("reviewId"), target_rid)

        code, _, accepted = overview_accept(1)
        save = accepted["stop"]["components"]["save"]
        self.assertEqual(
            (code, accepted["state"], save["state"], save["accepted"]), (200, "stopped", "stopped", 1), accepted
        )
        self.assertEqual(
            accepted["stop"]["saveAcceptances"],
            [{"stopId": accepted["stop"]["stopId"], "at": save["acceptedAt"], "accepted": 1}],
        )
        reported = json.dumps(accepted)
        for identifier in (*stale.values(), f"http://127.0.0.1:{restarted['port']}"):
            self.assertNotIn(identifier, reported)
        self.assertIsNone(serve.probe(restarted["port"]))
        self.assertEqual(serve.probe(host_info["port"]).get("reviewId"), host_rid)

    def test_accept_cannot_skip_a_page_that_reconnected_without_a_receipt(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)
        self.processes[0].kill()
        self.processes[0].wait(timeout=5)
        restarted, _ = self.start_server(target)
        # The same storage registers again in this run, then does not answer the save request.
        self.assertEqual(self.request(restarted, "POST", "/api/server/save-protection", page, rid)[0], 200)
        counted = self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(target), "--timeout", ".4"))
        save = counted["components"]["save"]
        self.assertEqual((save["unconfirmed"], save["unseen"]), (1, 0), counted)

        code, _, refused = self.request(
            restarted,
            "POST",
            "/api/server/stop",
            {"timeout": 0.4, "acceptUnconfirmed": 1},
            rid,
            timeout=8,
        )
        refused_save = refused["stop"]["components"]["save"]
        self.assertEqual(
            (code, refused["state"], refused_save.get("error"), refused_save.get("accepted")),
            (200, "incomplete", "save-protection-unconfirmed", None),
            refused,
        )
        self.assertFalse(refused["stop"].get("saveAcceptances"))
        self.assertEqual(serve.probe(restarted["port"]).get("reviewId"), rid)

        cli_refused = self.cli("serve.py", "stop", str(target), "--timeout", "3", "--accept-unconfirmed-saves")
        self.assertEqual(cli_refused.returncode, 2, cli_refused.stdout + cli_refused.stderr)
        self.assertIn("已经重新连接", cli_refused.stderr)
        self.assertEqual(serve.probe(restarted["port"]).get("reviewId"), rid)
        status = json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)
        self.assertEqual(status["components"]["save"]["error"], "save-protection-unconfirmed")
        self.assertNotIn("accepted", status["components"]["save"])

        # The reconnected page can still confirm. That receipt is what finishes the stop.
        final = self.stop_with_page_receipt(
            restarted, page, rid, lambda: self.cli("serve.py", "stop", str(target), "--timeout", "3")
        )
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)

    def test_failed_page_save_stays_unconfirmed_after_the_service_is_terminated(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)

        # The page cannot flush its queue: the stop stays incomplete and keeps HTTP running.
        first = self.stop_with_page_receipt(
            info, page, rid, lambda: self.cli("serve.py", "stop", str(target), "--timeout", "3"), saved=False
        )
        first_result = json.loads(first.stdout)
        self.assertEqual(
            (first.returncode, first_result["state"], first_result["components"]["save"]["error"]),
            (1, "incomplete", "save-protection-failed"),
            first.stdout + first.stderr,
        )
        # A delayed closing notice cannot supersede a failed receipt.
        self.assertEqual(
            self.request(info, "POST", "/api/server/save-protection", {**page, "closing": True}, rid)[0], 200
        )
        self.assertTrue(review_save.registered_pages(target, rid))
        self.processes[0].terminate()
        self.processes[0].wait(timeout=5)

        restarted, _ = self.start_server(target)
        self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(target), "--timeout", ".5"))
        final = self.stop_with_page_receipt(
            restarted, page, rid, lambda: self.cli("serve.py", "stop", str(target), "--timeout", "3")
        )
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)

    def test_stop_interrupted_after_the_page_receipt_keeps_waiting_for_it(self):
        rid = "a0" * 8
        directory = self.review("interrupted-save", rid)
        closing = self.root / "closing"
        program = (
            "import sys,time;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
            "import serve\n"
            "class SlowClose(serve.ReviewServer):\n"
            "    def server_close(self):\n"
            "        Path(sys.argv[3]).write_text('closing')\n"
            "        deadline=time.monotonic()+5\n"
            "        while time.monotonic()<deadline: time.sleep(.02)\n"
            "        super().server_close()\n"
            "serve.ReviewServer=SlowClose\n"
            "sys.exit(serve.serve(Path(sys.argv[2]),None,False,False))\n"
        )
        info, _ = self.start_server(directory, program=program, args=(closing,))
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", page, rid)[0], 200)

        def crash_before_the_listener_is_recorded_closed():
            self.assertTrue(self.wait_until(closing.exists), "the stop did not reach the service exit")
            self.processes[-1].kill()
            self.processes[-1].wait(timeout=5)

        interrupted = self.stop_with_page_receipt(
            info,
            page,
            rid,
            lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "3"),
            after_receipt=crash_before_the_listener_is_recorded_closed,
        )
        self.assertEqual(json.loads(interrupted.stdout)["state"], "stopping", interrupted.stdout)

        # The restart cannot tell that page ever finished: the stop never reached stopped.
        restarted, _ = self.start_server(directory)
        self.assert_save_unconfirmed(self.cli("serve.py", "stop", str(directory), "--timeout", ".5"))
        final = self.stop_with_page_receipt(
            restarted, page, rid, lambda: self.cli("serve.py", "stop", str(directory), "--timeout", "3")
        )
        self.assertEqual((final.returncode, json.loads(final.stdout)["state"]), (0, "stopped"), final.stdout)

    def test_interrupted_stop_can_be_observed_and_retried_while_service_is_running(self):
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        host_info, _ = self.start_server(host)
        target_info, _ = self.start_server(target)
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        save_path = "/api/server/save-protection"
        self.assertEqual(self.request(target_info, "POST", save_path, page, target_rid)[0], 200)
        stop_path = target / ".annotation-stop.json"
        overview_body = {"reviewId": target_rid, "scope": "workspace"}

        def stop_from_overview():
            return self.request(host_info, "POST", "/api/overview/stop", overview_body, host_rid, timeout=12)

        def challenge():
            return self.request(target_info, "POST", save_path, page, target_rid)[2]["request"]

        with ThreadPoolExecutor(max_workers=1) as executor:
            stop = executor.submit(stop_from_overview)
            self.assertTrue(self.wait_until(challenge))
            interrupted = stop_path.read_bytes()
            live = self.request(target_info, "GET", "/api/server/stop", rid=target_rid)[2]["stop"]
            self.assertEqual(live["state"], "stopping")
            self.assertEqual(
                self.request(target_info, "POST", save_path, {**page, **challenge(), "saved": False}, target_rid)[0],
                200,
            )
            self.assertEqual(stop.result()[2]["state"], "incomplete")

            # Restore the persisted state captured before the coordinator returned its result.
            with fsutil.flocked(target / ".annotation-stop-operation.lock", exclusive=True):
                fsutil.atomic_write(stop_path, interrupted.decode(), prefix=".fixture-")
            status = self.request(target_info, "GET", "/api/server/stop", rid=target_rid)[2]["stop"]
            self.assertEqual(
                (status["state"], status["incompleteReasons"].get("request"), status["stopId"]),
                ("incomplete", "stop-interrupted", live["stopId"]),
                status,
            )
            overview = self.request(host_info, "GET", "/api/overview?scope=workspace", rid=host_rid)[2]
            row = next(row for row in overview["reviews"] if row["reviewId"] == target_rid)
            self.assertEqual(row["stop"], status)
            queried = self.cli("serve.py", "stop", target_rid, "--status")
            self.assertEqual(json.loads(queried.stdout)["state"], "incomplete")
            self.assertEqual(stop_path.read_bytes(), interrupted)

            retry = executor.submit(stop_from_overview)
            self.assertTrue(self.wait_until(challenge))
            self.assertEqual(
                self.request(target_info, "POST", save_path, {**page, **challenge(), "saved": True}, target_rid)[0], 200
            )
            status = retry.result()[2]["stop"]
            self.assertEqual(
                (status["state"], status["stopId"], status["attempts"]), ("stopped", live["stopId"], 2), status
            )

    def test_overview_can_stop_its_own_service_and_confirm_the_socket_closed(self):
        rid = "2b" * 8
        target = self.review("target", rid)
        info, _ = self.start_server(target)
        code, _, result = self.request(
            info, "POST", "/api/overview/stop", {"reviewId": rid, "scope": "workspace"}, rid, timeout=12
        )
        self.assertEqual((code, result["reviewId"], result["state"]), (200, rid, "stopped"), result)
        self.assertIsNone(serve.probe(info["port"]))

    def test_cli_stop_without_background_work_preserves_review_and_other_service(self):
        rid, other_rid = "1a" * 8, "2b" * 8
        directory, other = self.review("target", rid), self.review("other", other_rid)
        bound = self.cli(
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "wait",
            "--harness",
            "Claude Code",
            "--session",
            "shared-session",
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        binding_before = (directory / ".agent-binding.json").read_bytes()
        info, _ = self.start_server(directory)
        other_info, _ = self.start_server(other)
        owned_port = ledger.get(rid)["port"]
        status, _, saved = self.request(info, "POST", "/api/notes", {"page": 1, "text": "Synthetic annotation"}, rid)
        self.assertEqual(status, 201, saved)

        stopped = self.cli("serve.py", "stop", rid[:8])

        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        result = json.loads(stopped.stdout)
        self.assertEqual((result["reviewId"], result["state"]), (rid, "stopped"))
        self.assertEqual(result["components"]["http"]["state"], "stopped")
        self.assertEqual(result["components"]["waiters"]["state"], "stopped")
        self.assertEqual(result["components"]["agent"]["state"], "stopped")
        self.assertIsNotNone(result.get("stopId"))
        self.assertEqual(info["pid"], result["components"]["http"]["pid"])
        self.assertIsNotNone(self.processes[0].wait(timeout=5))
        status, _, health = self.request(other_info, "GET", "/api/health")
        self.assertEqual(status, 200, health)
        self.assertEqual(ledger.get(rid)["port"], owned_port)
        self.assertEqual((directory / ".agent-binding.json").read_bytes(), binding_before)
        shown = self.cli("notes.py", "show", str(directory), "--json")
        self.assertEqual(shown.returncode, 0, shown.stdout + shown.stderr)
        self.assertEqual([n["text"] for n in json.loads(shown.stdout)["notes"]], ["Synthetic annotation"])

        queried = self.cli("serve.py", "stop", rid, "--status")
        repeated = self.cli("serve.py", "stop", rid)
        self.assertEqual(queried.returncode, 0, queried.stdout + queried.stderr)
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual(json.loads(queried.stdout)["state"], "stopped")
        self.assertEqual(json.loads(repeated.stdout)["stopId"], result["stopId"])
        state_path = directory / ".annotation-stop.json"
        if os.name == "nt":
            fsutil.check_private_regular_file(state_path, error_prefix="stop")
        else:
            self.assertEqual(state_path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(rid, ledger.load()["reviews"].get("stop", {}))

    def test_stop_exits_waiter_and_only_explicit_start_reopens_the_review(self):
        rid = "3c" * 8
        directory = self.review("waiting", rid)
        bound = self.cli(
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "wait",
            "--harness",
            "Claude Code",
            "--session",
            "shared-session",
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        info, _ = self.start_server(directory)
        waiter_env = {**self.env, "AE_HARNESS": "Claude Code", "AE_SESSION_ID": "shared-session"}
        waiter = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "notes.py"), "wait", str(directory), "--timeout", "30", "--interval", ".05"],
            env=waiter_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.processes.append(waiter)
        marker = ledger.wait_file(directory, waiter.pid)
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(marker.exists(), "waiter did not publish its marker")

        stopped = self.cli("serve.py", "stop", rid, "--timeout", "3")

        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        stdout, stderr = waiter.communicate(timeout=5)
        self.assertEqual(waiter.returncode, 4, stdout + stderr)
        self.assertFalse(marker.exists())
        rewait = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "wait", str(directory), "--timeout", ".2", "--interval", ".05"],
            env=waiter_env,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(rewait.returncode, 4, rewait.stdout + rewait.stderr)
        self.assertFalse(marker.exists())

        restarted_info, restarted_health = self.start_server(directory)
        state = self.cli("serve.py", "stop", rid, "--status")
        self.assertEqual(json.loads(state.stdout)["state"], "active")
        status, _, submitted = self.request(
            restarted_info,
            "POST",
            "/api/handoff",
            {"message": "after explicit start", "receiverBindingId": restarted_health["receiver"]["bindingId"]},
            rid,
        )
        self.assertEqual(status, 200, submitted)
        self.assertEqual(submitted["handoff"]["latest"]["status"], "pending")
        final_stop = self.cli("serve.py", "stop", rid, "--timeout", "3")
        self.assertEqual(final_stop.returncode, 0, final_stop.stdout + final_stop.stderr)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_event_stop_cancels_only_this_reviews_turn_and_requires_confirmation(self):
        desktop = Desktop(self.root / "desktop.sock")
        self.addCleanup(desktop.close)
        target_rid, other_rid = "4d" * 8, "5e" * 8
        target, other = self.review("event-target", target_rid), self.review("event-other", other_rid)
        for directory in (target, other):
            bound = self.cli(
                "wakeup.py",
                "bind",
                str(directory),
                "--adapter",
                "codex-desktop",
                "--thread",
                THREAD,
                "--socket",
                str(desktop.path),
            )
            self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        target_info, target_health = self.start_server(target)
        other_info, other_health = self.start_server(other)
        for rid, info, health in ((target_rid, target_info, target_health), (other_rid, other_info, other_health)):
            status, _, submitted = self.request(
                info,
                "POST",
                "/api/handoff",
                {"message": "synthetic event work", "receiverBindingId": health["receiver"]["bindingId"]},
                rid,
            )
            self.assertEqual(status, 200, submitted)
        deadline = time.monotonic() + 5
        while (
            len([r for r in desktop.requests if r["method"] == "thread-follower-start-turn"]) < 2
            and time.monotonic() < deadline
        ):
            time.sleep(0.03)
        starts = [r for r in desktop.requests if r["method"] == "thread-follower-start-turn"]
        self.assertEqual(len(starts), 2)

        stopped = self.cli("serve.py", "stop", target_rid, "--timeout", "3")

        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        result = json.loads(stopped.stdout)
        self.assertEqual(result["state"], "stopped")
        self.assertTrue(result["components"]["agent"]["confirmed"])
        self.assertEqual(len(desktop.cancelled), 1)
        cancellation = desktop.cancelled[0]
        self.assertEqual(cancellation["conversationId"], THREAD)
        self.assertEqual(cancellation["reviewId"], target_rid)
        self.assertEqual(cancellation["bindingId"], target_health["receiver"]["bindingId"])
        self.assertNotEqual(cancellation["bindingId"], other_health["receiver"]["bindingId"])
        self.assertTrue(cancellation["turnId"].startswith("turn-"))
        status, _, health = self.request(other_info, "GET", "/api/health")
        self.assertEqual(status, 200, health)
        repeated = self.cli("serve.py", "stop", target_rid)
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual(len(desktop.cancelled), 1, "an already confirmed turn must not be cancelled again")

        restarted_info, restarted_health = self.start_server(target)
        self.assertEqual(restarted_health["receiver"]["bindingId"], target_health["receiver"]["bindingId"])
        deadline = time.monotonic() + 5
        while (
            len([r for r in desktop.requests if r["method"] == "thread-follower-start-turn"]) < 3
            and time.monotonic() < deadline
        ):
            time.sleep(0.03)
        starts = [r for r in desktop.requests if r["method"] == "thread-follower-start-turn"]
        self.assertEqual(len(starts), 3, "explicit start should recover a cancelled, still unclaimed delivery")
        self.assertNotEqual(
            starts[0]["params"]["turnStart"]["request"]["clientUserMessageId"],
            starts[-1]["params"]["turnStart"]["request"]["clientUserMessageId"],
        )
        final_stop = self.cli("serve.py", "stop", target_rid, "--timeout", "2")
        self.assertEqual(final_stop.returncode, 0, final_stop.stdout + final_stop.stderr)
        self.assertEqual(len(desktop.cancelled), 2)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_rejected_cancel_is_incomplete_blocks_new_work_and_retries_same_stop(self):
        desktop = Desktop(self.root / "desktop.sock")
        self.addCleanup(desktop.close)
        rid = "6f" * 8
        directory = self.review("reject-cancel", rid)
        bound = self.cli(
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "codex-desktop",
            "--thread",
            THREAD,
            "--socket",
            str(desktop.path),
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        info, health = self.start_server(directory)
        status, _, created = self.request(info, "POST", "/api/notes", {"page": 1, "text": "keep this saved note"}, rid)
        self.assertEqual(status, 201, created)
        note = created["note"]
        status, _, submitted = self.request(
            info,
            "POST",
            "/api/handoff",
            {"message": "work to reject cancellation", "receiverBindingId": health["receiver"]["bindingId"]},
            rid,
        )
        self.assertEqual(status, 200, submitted)
        deadline = time.monotonic() + 5
        while (
            not any(r["method"] == "thread-follower-start-turn" for r in desktop.requests)
            and time.monotonic() < deadline
        ):
            time.sleep(0.03)
        self.assertTrue(any(r["method"] == "thread-follower-start-turn" for r in desktop.requests))
        desktop.cancel_mode = "reject"

        first = self.cli("serve.py", "stop", rid, "--timeout", "2")

        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        initial = json.loads(first.stdout)
        self.assertEqual(initial["state"], "incomplete")
        self.assertEqual(initial["components"]["agent"]["failures"][0]["code"], "agent-cancel-rejected")
        status, _, current_health = self.request(info, "GET", "/api/health")
        self.assertEqual(status, 200, current_health)
        status, _, rejected = self.request(
            info,
            "POST",
            "/api/handoff",
            {"message": "must not start during stop", "receiverBindingId": health["receiver"]["bindingId"]},
            rid,
        )
        self.assertEqual(status, 409, rejected)
        self.assertEqual(rejected["code"], "review-stopped")
        note_path = "/api/notes/" + note["id"]
        for method, path, body in (
            ("POST", "/api/notes", {"page": 1, "text": "late save"}),
            ("POST", "/api/notes/import", {"notes": [{"page": 1, "text": "late import"}]}),
            ("PATCH", note_path, {"text": "late edit"}),
            ("DELETE", note_path, {}),
        ):
            status, _, late_note = self.request(info, method, path, body, rid)
            self.assertEqual((status, late_note.get("code")), (409, "review-stopped"), late_note)
        self.assertEqual(self.request(info, "GET", "/api/notes")[2]["notes"], [note])
        other_rid = "74" * 8
        other = self.review("archive-other", other_rid)
        other_info, _ = self.start_server(other)
        for archived in (True, False):
            status, _, result = self.request(
                info, "POST", "/api/overview/archive", {"reviewId": other_rid, "archived": archived}, rid
            )
            self.assertEqual(
                (status, result.get("reviewId"), result.get("archived")), (200, other_rid, archived), result
            )
            self.assertEqual((other / ".annotation-archived").exists(), archived)
        _, _, batches = self.request(info, "GET", "/api/handoff")
        self.assertEqual(batches["total"], 1)
        queried = self.cli("serve.py", "stop", rid, "--status")
        self.assertEqual(queried.returncode, 0, queried.stdout + queried.stderr)
        self.assertEqual(json.loads(queried.stdout)["state"], "incomplete")

        desktop.cancel_mode = "confirm"
        retried = self.cli("serve.py", "stop", rid, "--timeout", "2")
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        final = json.loads(retried.stdout)
        self.assertEqual(final["state"], "stopped")
        self.assertEqual(final["stopId"], initial["stopId"])
        _, _, overview = self.request(other_info, "GET", "/api/overview?scope=workspace", rid=other_rid)
        stopped = next(row["stop"] for row in overview["reviews"] if row["reviewId"] == rid)
        self.assertEqual(stopped["components"]["agent"], {"state": "stopped"})
        self.assertEqual(batches["latest"]["status"], "pending")
        self.assertEqual(len(desktop.cancelled), 2)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_retry_protects_browser_changes_after_the_first_save_was_confirmed(self):
        desktop = Desktop(self.root / "desktop-retry-save.sock")
        self.addCleanup(desktop.close)
        host_rid, target_rid = "1a" * 8, "2b" * 8
        host, target = self.review("host", host_rid), self.review("target", target_rid)
        self.bind_desktop(target, desktop)
        self.deliver_analysis(target, "Synthetic pending turn")
        host_info, _ = self.start_server(host)
        target_info, _ = self.start_server(target)
        desktop.cancel_mode = "reject"

        first = self.cli("serve.py", "stop", target_rid, "--timeout", "2")
        initial = json.loads(first.stdout)
        self.assertEqual(
            (first.returncode, initial["state"], initial["components"]["save"]["state"]),
            (1, "incomplete", "stopped"),
            initial,
        )
        page = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        save_path = "/api/server/save-protection"
        self.assertEqual(self.request(target_info, "POST", save_path, page, target_rid)[0], 200)

        desktop.cancel_mode = "confirm"
        with ThreadPoolExecutor(max_workers=1) as executor:
            retry = executor.submit(
                self.request,
                host_info,
                "POST",
                "/api/overview/stop",
                {"reviewId": target_rid, "scope": "workspace"},
                host_rid,
                timeout=12,
            )
            requests = []

            def challenged():
                if retry.done():
                    return False
                try:
                    request = self.request(target_info, "POST", save_path, page, target_rid)[2]["request"]
                except OSError:
                    return False
                if request:
                    requests.append(request)
                return bool(request)

            self.assertTrue(self.wait_until(challenged, timeout=2), "the new browser changes need a fresh receipt")
            request = requests[0]
            self.assertEqual(request["stopId"], initial["stopId"])
            self.assertEqual(len(desktop.cancelled), 1)
            headers = {"X-AE-Page": page["pageId"], "X-AE-Save-Token": request["token"]}
            annotation = {"page": 1, "text": "Synthetic annotation queued after partial stop"}
            self.assertEqual(self.request(target_info, "POST", "/api/notes", annotation, target_rid, headers)[0], 201)
            self.assertEqual(
                self.request(target_info, "POST", save_path, {**page, **request, "saved": True}, target_rid)[0], 200
            )
            code, _, stopped = retry.result()
            self.assertEqual((code, stopped["state"]), (200, "stopped"), stopped)

        def stop_restarted_target():
            stopped = self.cli("serve.py", "stop", target_rid, "--timeout", "3")
            self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
            self.assertEqual(json.loads(stopped.stdout)["components"]["hooks"]["workers"], [])

        def close_restarted_page():
            info = serve.read_status(target)
            if info is not None:
                code, _, result = self.request(info, "POST", save_path, {**page, "closing": True}, target_rid)
                self.assertEqual(code, 200, result)

        # Cleanup runs in reverse order, including when startup or the page's closing request raises.
        self.addCleanup(stop_restarted_target)
        self.addCleanup(close_restarted_page)
        desktop.start_hold = threading.Event()
        self.addCleanup(desktop.start_hold.set)
        restarted, _ = self.start_server(target)
        code, _, doc = self.request(restarted, "GET", "/api/notes", rid=target_rid)
        self.assertEqual((code, [note["text"] for note in doc["notes"]]), (200, [annotation["text"]]))
        self.assertTrue(
            self.wait_until(lambda: sum(r["method"] == "thread-follower-start-turn" for r in desktop.requests) == 2),
            "the restart should dispatch the pending analysis again",
        )

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_concurrent_stops_share_a_single_cancellation(self):
        desktop = Desktop(self.root / "desktop-concurrent.sock")
        self.addCleanup(desktop.close)
        desktop.cancel_hold = threading.Event()
        rid = "71" * 8
        directory = self.review("concurrent", rid)
        self.bind_desktop(directory, desktop)
        self.deliver_analysis(directory, "Synthetic pending turn")
        command = [sys.executable, str(SCRIPTS / "serve.py"), "stop", rid, "--timeout", "3"]
        first = subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.processes.append(first)
        try:
            self.assertTrue(self.wait_until(lambda: len(desktop.cancelled) == 1))
            state_file = directory / ".annotation-stop.json"
            second = subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.processes.append(second)
            # The original race starts the second attempt before the first confirmation.
            self.wait_until(lambda: json.loads(state_file.read_text())["attempts"] > 1, timeout=0.6)
        finally:
            desktop.cancel_hold.set()
        results = []
        for process in (first, second):
            stdout, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 0, stdout + stderr)
            results.append(json.loads(stdout))
        self.assertEqual(results[0]["stopId"], results[1]["stopId"])
        self.assertEqual(len(desktop.cancelled), 1)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_transfer_waits_for_confirmation_of_unclaimed_desktop_turn(self):
        desktop = Desktop(self.root / "desktop-transfer.sock")
        self.addCleanup(desktop.close)
        rid = "72" * 8
        directory = self.review("transfer", rid)
        self.bind_desktop(directory, desktop)
        delivered = self.deliver_analysis(directory, "Accepted, still unclaimed")
        command = (
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "wait",
            "--replace",
            "--harness",
            "Claude Code",
            "--session",
            "replacement",
        )

        early = self.cli(*command)
        self.assertEqual(early.returncode, 2, early.stdout + early.stderr)
        self.assertIn("delivery-in-progress", early.stderr)
        self.assertEqual(self.cli("wakeup.py", "unbind", str(directory)).returncode, 2)
        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual([item["turnId"] for item in desktop.cancelled], [delivered["turnId"]])
        replaced = self.cli(*command)
        self.assertEqual(replaced.returncode, 0, replaced.stdout + replaced.stderr)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_stop_confirms_the_desktop_turn_of_a_voided_analysis_round(self):
        desktop = Desktop(self.root / "desktop.sock")
        self.addCleanup(desktop.close)
        rid = "75" * 8
        directory = self.review("voided-turn", rid)
        self.bind_desktop(directory, desktop)
        delivered = self.deliver_analysis(directory, "Voided after desktop delivery")
        aid, _ = analysis_store.find_by_round(directory, delivered["seq"])
        checkpoint = analysis_store.seal_checkpoint(directory, aid)["checkpoints"][-1]["id"]
        state = analysis_store.fork_line(directory, aid, checkpoint)
        self.assertEqual(state["rounds"][0]["status"], "void")
        self.assertEqual(self.cli("wakeup.py", "unbind", str(directory)).returncode, 2)

        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual([item["turnId"] for item in desktop.cancelled], [delivered["turnId"]])

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_interrupted_connection_does_not_leave_an_active_turn(self):
        desktop = Desktop(self.root / "desktop.sock")
        self.addCleanup(desktop.close)
        rid = "76" * 8
        directory = self.review("connecting", rid)
        self.bind_desktop(directory, desktop)
        _, seq = analysis_store.start_question(directory, "Interrupted before dispatch", by="fixture")
        binding = wakeup.load_binding(directory)
        desktop.owner_hold = threading.Event()
        delivery = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "wakeup.py"), "deliver", str(directory)],
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.processes.append(delivery)
        delivery.stdin.write(
            json.dumps(
                {
                    "app": "annotation-everything",
                    "reviewId": rid,
                    "reviewDir": str(directory),
                    "bindingId": binding["bindingId"],
                    "event": "analysis",
                    "seq": seq,
                }
            )
        )
        delivery.stdin.close()
        history = directory / ".agent-deliveries.json"
        try:
            self.assertTrue(self.wait_until(history.exists))
            self.assertEqual(next(iter(json.loads(history.read_text())["items"].values()))["state"], "connecting")
            delivery.terminate()
            delivery.wait(timeout=3)
        finally:
            desktop.owner_hold.set()

        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(self.cli("wakeup.py", "unbind", str(directory)).returncode, 0)
        self.assertFalse(desktop.turns)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_stop_timeout_includes_persisting_cancellation_confirmation(self):
        desktop = Desktop(self.root / "desktop.sock")
        self.addCleanup(desktop.close)
        desktop.cancel_hold = threading.Event()
        rid = "77" * 8
        directory = self.review("cancel-record", rid)
        self.bind_desktop(directory, desktop)
        self.deliver_analysis(directory, "Cancel while an existing worker holds the write lock")
        stopper = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), "stop", rid, "--timeout", "1"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.processes.append(stopper)
        try:
            self.assertTrue(self.wait_until(lambda: len(desktop.cancelled) == 1))
            with fsutil.flocked(directory / ".notes.lock", exclusive=True):
                desktop.cancel_hold.set()
                stdout, stderr = stopper.communicate(timeout=3)
                self.assertEqual(stopper.returncode, 1, stdout + stderr)
                state = json.loads(stdout)
                self.assertEqual(state["components"]["agent"]["failures"][0]["code"], "agent-record-timeout")
        finally:
            desktop.cancel_hold.set()
        retried = self.cli("serve.py", "stop", rid)
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertEqual(json.loads(retried.stdout)["stopId"], state["stopId"])

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_explicit_reuse_recovers_a_cancelled_unclaimed_turn_after_partial_stop(self):
        desktop = Desktop(self.root / "desktop-reuse.sock")
        self.addCleanup(desktop.close)
        rid = "73" * 8
        directory = self.review("reuse-delivery", rid)
        self.bind_desktop(directory, desktop)
        first = self.deliver_analysis(directory, "Cancel this turn")
        second = self.deliver_analysis(directory, "Reject cancellation of this turn")
        desktop.rejected_turns.add(second["turnId"])
        info, _ = self.start_server(directory)
        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
        self.assertEqual(json.loads(stopped.stdout)["components"]["agent"]["confirmedTurns"], [first["turnId"]])

        reused = self.cli("serve.py", str(directory), "--no-open")
        self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
        self.assertEqual(serve.read_status(directory)["pid"], info["pid"])
        self.assertTrue(
            self.wait_until(lambda: len(desktop.turns) == 3), "reusing the service should redeliver the cancelled turn"
        )
        # 桌面端在回复前就登记了轮次。等投递回执落盘并主动停止服务，避免临时目录清理与写入竞争。
        (replacement,) = set(desktop.turns.values()) - {first["turnId"], second["turnId"]}

        def replacement_recorded():
            history = json.loads((directory / wakeup.DELIVERY_FILE).read_text(encoding="utf-8"))
            return any(
                row.get("seq") == first["seq"] and row.get("turnId") == replacement and row.get("state") == "accepted"
                for row in history["items"].values()
            )

        self.assertTrue(self.wait_until(replacement_recorded), "the new turn was not recorded for the cancelled round")
        desktop.rejected_turns.clear()
        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertIn(replacement, json.loads(stopped.stdout)["components"]["agent"]["confirmedTurns"])
        self.assertEqual(self.processes[-1].wait(timeout=5), 0)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_accept_only_and_timeout_are_capability_gaps_not_stop_confirmations(self):
        for rid, mode, expected in (
            ("7a" * 8, "accept", "agent-cancel-confirmation-required"),
            ("8a" * 8, "timeout", "agent-cancel-timeout"),
        ):
            with self.subTest(mode=mode):
                desktop = Desktop(self.root / ("desktop-" + mode + ".sock"))
                self.addCleanup(desktop.close)
                directory = self.review("cancel-" + mode, rid)
                bound = self.cli(
                    "wakeup.py",
                    "bind",
                    str(directory),
                    "--adapter",
                    "codex-desktop",
                    "--thread",
                    THREAD,
                    "--socket",
                    str(desktop.path),
                )
                self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
                info, health = self.start_server(directory)
                status, _, submitted = self.request(
                    info,
                    "POST",
                    "/api/handoff",
                    {"message": "cancellation " + mode, "receiverBindingId": health["receiver"]["bindingId"]},
                    rid,
                )
                self.assertEqual(status, 200, submitted)
                deadline = time.monotonic() + 5
                while (
                    not any(r["method"] == "thread-follower-start-turn" for r in desktop.requests)
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.03)
                desktop.cancel_mode = mode

                stopped = self.cli("serve.py", "stop", rid, "--timeout", ".2")

                self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
                result = json.loads(stopped.stdout)
                self.assertEqual(result["state"], "incomplete")
                self.assertEqual(result["components"]["agent"]["failures"][0]["code"], expected)
                self.assertIn("capabilityGap", result["components"]["agent"])
                status, _, _ = self.request(info, "GET", "/api/health")
                self.assertEqual(status, 200)
                desktop.cancel_mode = "confirm"
                if mode == "timeout":
                    time.sleep(0.6)
                retried = self.cli("serve.py", "stop", rid, "--timeout", "2")
                self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
                self.assertEqual(json.loads(retried.stdout)["stopId"], result["stopId"])

    def test_processing_work_survives_interruption_and_requires_explicit_completion(self):
        rid = "9b" * 8
        directory = self.review("processing", rid)
        bound = self.cli(
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "wait",
            "--harness",
            "Claude Code",
            "--session",
            "shared-session",
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        info, health = self.start_server(directory)
        status, _, submitted = self.request(
            info,
            "POST",
            "/api/handoff",
            {"message": "claimed work", "receiverBindingId": health["receiver"]["bindingId"]},
            rid,
        )
        self.assertEqual(status, 200, submitted)
        owner_env = {**self.env, "AE_HARNESS": "Claude Code", "AE_SESSION_ID": "shared-session"}
        claimed = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "claim", str(directory)],
            env=owner_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)

        first = self.cli("serve.py", "stop", rid, "--timeout", "1")
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        initial = json.loads(first.stdout)
        self.assertEqual(initial["components"]["agent"]["error"], "agent-cancellation-unsupported")
        self.assertIn("capabilityGap", initial["components"]["agent"])
        status, _, _ = self.request(info, "GET", "/api/health")
        self.assertEqual(status, 200)
        server_process = next(process for process in self.processes if process.pid == info["pid"])
        server_process.terminate()
        server_process.wait(timeout=5)

        resumed = self.cli("serve.py", "stop", rid, "--timeout", "1")
        self.assertEqual(resumed.returncode, 1, resumed.stdout + resumed.stderr)
        recovered = json.loads(resumed.stdout)
        self.assertEqual(recovered["stopId"], initial["stopId"])
        self.assertEqual(recovered["components"]["http"]["state"], "stopped")
        self.assertEqual(recovered["components"]["agent"]["state"], "incomplete")
        _, restarted_health = self.start_server(directory)
        self.assertEqual(restarted_health["receiver"]["bindingId"], health["receiver"]["bindingId"])
        self.assertEqual(self.cli("notes.py", "batches", str(directory), "--json").returncode, 0)
        batches = json.loads(self.cli("notes.py", "batches", str(directory), "--json").stdout)
        self.assertEqual(batches["latest"]["status"], "claimed")
        self.assertEqual(json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)["state"], "active")
        done = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "done", str(directory), "--seq", "1"],
            env=owner_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        final = self.cli("serve.py", "stop", rid, "--timeout", "2")
        self.assertEqual(final.returncode, 0, final.stdout + final.stderr)

    def test_stop_waits_for_the_review_write_lock_before_http_shutdown(self):
        rid = "ab" * 8
        directory = self.review("save-protection", rid)
        info, _ = self.start_server(directory)
        with fsutil.flocked(directory / ".notes.lock", exclusive=True):
            stopped = self.cli("serve.py", "stop", rid, "--timeout", ".1")
            self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
            result = json.loads(stopped.stdout)
            self.assertEqual(result["state"], "incomplete")
            self.assertEqual(result["components"]["save"]["error"], "save-protection-timeout")
            status, _, _ = self.request(info, "GET", "/api/health")
            self.assertEqual(status, 200)
        status, _, rejected = self.request(info, "POST", "/api/notes", {"page": 1, "text": "late save"}, rid)
        self.assertEqual((status, rejected.get("code")), (409, "review-stopped"), rejected)
        status, _, stale = self.request(
            info,
            "POST",
            "/api/server/stop",
            {"waitForExit": True, "expectedStop": {"stopId": None, "attempts": 0}},
            rid,
        )
        self.assertEqual((status, stale["state"], stale["stop"]["attempts"]), (200, "incomplete", 1))
        self.assertEqual(stale["stop"]["stopId"], result["stopId"])
        retried = self.cli("serve.py", "stop", rid, "--timeout", "2")
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertEqual(json.loads(retried.stdout)["stopId"], result["stopId"])

    @unittest.skipUnless(hasattr(signal, "SIGSTOP"), "POSIX SIGSTOP required")
    def test_unresponsive_live_http_process_is_not_reported_stopped(self):
        rid = "cd" * 8
        directory = self.review("unresponsive", rid)
        info, _ = self.start_server(directory)
        os.kill(info["pid"], signal.SIGSTOP)
        try:
            stopped = self.cli("serve.py", "stop", rid, "--timeout", ".1")
            self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
            result = json.loads(stopped.stdout)
            self.assertEqual(result["state"], "incomplete")
            self.assertEqual(result["components"]["http"]["error"], "http-status-unconfirmed")
            self.assertIsNone(next(process for process in self.processes if process.pid == info["pid"]).poll())
        finally:
            os.kill(info["pid"], signal.SIGCONT)
        retried = self.cli("serve.py", "stop", rid, "--timeout", "2")
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertEqual(json.loads(retried.stdout)["stopId"], result["stopId"])

    def test_unresponsive_http_socket_is_not_reported_stopped(self):
        rid = "ce" * 8
        directory = self.review("unresponsive-socket", rid)
        port_file = self.root / "stub.port"
        ready_file = self.root / "stub.ready"
        stub = (
            "import json, socket, sys, time\n"
            "from pathlib import Path\n"
            "srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
            "srv.bind(('127.0.0.1', 0))\n"
            "srv.listen(4)\n"
            "Path(sys.argv[1]).write_text(str(srv.getsockname()[1]))\n"
            "Path(sys.argv[2]).write_text('ready')\n"
            "conns = []\n"
            "while True:\n"
            "    c, _ = srv.accept()\n"
            "    conns.append(c)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", stub, str(port_file), str(ready_file)],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.processes.append(proc)
        self.assertTrue(self.wait_until(ready_file.exists))
        port = int(port_file.read_text(encoding="utf-8"))
        (directory / serve.STATUS_FILE).write_text(
            json.dumps({"app": serve.APP, "version": serve.VERSION, "pid": proc.pid, "port": port}),
            encoding="utf-8",
        )
        stopped = self.cli("serve.py", "stop", rid, "--timeout", ".2")
        self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
        result = json.loads(stopped.stdout)
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["components"]["http"]["error"], "http-status-unconfirmed")
        self.assertIsNone(proc.poll())

    def test_stop_rejects_ambiguous_unknown_and_invalid_timeout_without_creating_state(self):
        first_rid = "abcd" + "0" * 12
        second_rid = "abcd" + "1" * 12
        first = self.review("ambiguous-first", first_rid)
        self.review("ambiguous-second", second_rid)
        for target in ("a", "dead", "abcd"):
            result = self.cli("serve.py", "stop", target)
            self.assertEqual(result.returncode, 2, target + result.stdout + result.stderr)
        invalid_timeout = self.cli("serve.py", "stop", first_rid, "--timeout", "-1")
        self.assertEqual(invalid_timeout.returncode, 2, invalid_timeout.stdout + invalid_timeout.stderr)
        self.assertFalse((first / ".annotation-stop.json").exists())
        stopped = self.cli("serve.py", "stop", first_rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        queried = self.cli("serve.py", "stop-status", first_rid)
        self.assertEqual(queried.returncode, 0, queried.stdout + queried.stderr)
        self.assertEqual(json.loads(queried.stdout)["state"], "stopped")

    def test_legacy_service_returns_upgrade_required_without_stopping_http(self):
        rid = "de" * 8
        directory = self.review("legacy-stop", rid)
        program = (
            "import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
            "import serve;serve.FEATURES=[f for f in serve.FEATURES if f!='stop-review'];"
            "server=serve.ReviewServer(Path(sys.argv[2]),0,log_to_file=False);"
            "serve.write_status(server);server.serve_forever()"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", program, str(SCRIPTS), str(directory)],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.processes.append(process)
        deadline = time.monotonic() + 5
        health = None
        while time.monotonic() < deadline:
            info = serve.read_status(directory)
            if info and info.get("pid") == process.pid:
                health = serve.probe(info["port"], timeout=0.2)
                if health and health.get("reviewId") == rid:
                    break
            time.sleep(0.03)
        self.assertIsNotNone(health)
        self.assertNotIn("stop-review", health["features"])

        stopped = self.cli("serve.py", "stop", rid, "--timeout", ".2")

        self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
        result = json.loads(stopped.stdout)
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["components"]["http"]["error"], "upgrade-required")
        self.assertIsNone(process.poll())
        status, _, current = self.request(info, "GET", "/api/health")
        self.assertEqual(status, 200, current)

    def test_explicit_start_reopens_incomplete_review_even_when_reusing_service(self):
        for index, mode in enumerate(("cli", "overview")):
            with self.subTest(mode=mode):
                rid = ("e" + str(index)) * 8
                directory = self.review("restart-" + mode, rid)
                info, _ = self.start_server(directory)
                with fsutil.flocked(directory / ".notes.lock", exclusive=True):
                    stopped = self.cli("serve.py", "stop", rid, "--timeout", ".1")
                    self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
                self.assertEqual(self.request(info, "POST", "/api/server/resume", {})[0], 409)
                port = info["port"]
                headers = {"Host": f"127.0.0.1:{port}", "X-AE-Review": rid, "Content-Type": "application/json"}
                self.assertEqual(serve._req(port, "POST", "/api/server/resume", headers, {})[0], 403)
                headers.update(Origin=f"http://127.0.0.1:{port}")
                headers["Content-Type"] = "text/plain"
                self.assertEqual(serve._req(port, "POST", "/api/server/resume", headers, {})[0], 415)
                self.assertEqual(
                    json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)["state"], "incomplete"
                )
                if mode == "cli":
                    started = self.cli("serve.py", str(directory), "--no-open")
                    self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
                else:
                    host_rid = "f0" * 8
                    host = self.review("overview-host", host_rid)
                    host_info, _ = self.start_server(host)
                    status, _, started = self.request(
                        host_info, "POST", "/api/overview/start", {"reviewId": rid}, host_rid
                    )
                    self.assertEqual(status, 200, started)
                state = json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)
                self.assertEqual(state["state"], "active")
                status, _, submitted = self.request(
                    info, "POST", "/api/handoff", {"message": "explicit reuse start"}, rid
                )
                self.assertEqual(status, 200, submitted)
                final = self.cli("serve.py", "stop", rid, "--timeout", "2")
                self.assertEqual(final.returncode, 0, final.stdout + final.stderr)

    def test_http_is_not_confirmed_stopped_until_server_close_finishes(self):
        rid = "a0" * 8
        directory = self.review("slow-close", rid)
        closing, release = self.root / "closing", self.root / "release-close"
        program = (
            "import sys,time;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
            "import serve\n"
            "class SlowClose(serve.ReviewServer):\n"
            "    def server_close(self):\n"
            "        Path(sys.argv[2]).write_text('closing')\n"
            "        deadline=time.monotonic()+5\n"
            "        while not Path(sys.argv[3]).exists() and time.monotonic()<deadline: time.sleep(.02)\n"
            "        super().server_close()\n"
            "serve.ReviewServer=SlowClose\n"
            "sys.exit(serve.serve(Path(sys.argv[4]),None,False,False))\n"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", program, str(SCRIPTS), str(closing), str(release), str(directory)],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.processes.append(process)
        info = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            candidate = serve.read_status(directory)
            if candidate and candidate.get("pid") == process.pid and serve.probe(candidate["port"], timeout=0.2):
                info = candidate
                break
            time.sleep(0.03)
        self.assertIsNotNone(info)
        stopper = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), "stop", rid, "--timeout", "3"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 5
        while not closing.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(closing.exists(), "server did not enter server_close")
        try:
            state = json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)
            self.assertNotEqual(state["state"], "stopped")
            self.assertIsNone(process.poll())
            with socket.socket() as probe:
                probe.settimeout(0.2)
                probe.connect(("127.0.0.1", info["port"]))
        finally:
            release.write_text("close")
        stdout, stderr = stopper.communicate(timeout=8)
        self.assertEqual(stopper.returncode, 0, stdout + stderr)
        process.wait(timeout=5)
        final = json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)
        self.assertEqual(final["state"], "stopped")

    def test_page_stop_response_confirms_the_listener_has_closed(self):
        rid = "a4" * 8
        directory = self.review("page-stop", rid)
        closing, release = self.root / "closing", self.root / "release-close"
        program = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import serve

class SlowClose(serve.ReviewServer):
    def server_close(self):
        Path(sys.argv[3]).touch()
        deadline = time.monotonic() + 3
        while not Path(sys.argv[4]).exists() and time.monotonic() < deadline:
            time.sleep(.02)
        super().server_close()

serve.ReviewServer = SlowClose
sys.exit(serve.serve(Path(sys.argv[2]), None, False, False))
"""
        info, health = self.start_server(directory, program=program, args=(closing, release))
        self.assertIn("stop-review-status", health["features"])
        self.assertEqual(self.request(info, "GET", "/api/server/stop")[0], 409)
        self.assertEqual(self.request(info, "GET", "/api/server/stop", rid="fe" * 8)[0], 409)
        status, _, body = self.request(info, "GET", "/api/server/stop", rid=rid)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["reviewId"], body["stop"]["state"]), (rid, "active"))
        with ThreadPoolExecutor(max_workers=1) as executor:
            stop = executor.submit(
                self.request,
                info,
                "POST",
                "/api/server/stop",
                {"timeout": 2, "waitForExit": True, "expectedStop": {"stopId": None, "attempts": 0}},
                rid,
            )
            try:
                self.assertTrue(self.wait_until(closing.exists, timeout=2))
                self.assertFalse(stop.done(), "browser saw a response while the listener was open")
            finally:
                release.touch()
            status, _, body = stop.result(timeout=4)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["state"], body["stop"]["components"]["http"]["state"]), ("stopped", "stopped"))
        self.assertNotIn("pid", body["stop"]["components"]["http"])
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", info["port"])), 0)
        self.assertEqual(self.processes[-1].wait(timeout=5), 0)

    def test_start_waits_for_shutdown_even_when_the_stop_client_disconnects(self):
        rid = "a1" * 8
        directory = self.review("disconnect", rid)
        replying, release = self.root / "replying", self.root / "release"
        program = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import serve

class DisconnectOnStop(serve.Handler):
    def _json(self, status, body):
        if self.path == "/api/server/stop" and body.get("stopping"):
            Path(sys.argv[3]).touch()
            deadline = time.monotonic() + 5
            while not Path(sys.argv[4]).exists() and time.monotonic() < deadline:
                time.sleep(.02)
            raise BrokenPipeError("synthetic disconnected client")
        super()._json(status, body)

serve.Handler = DisconnectOnStop
sys.exit(serve.serve(Path(sys.argv[2]), None, False, False))
"""
        info, _ = self.start_server(directory, program=program, args=(replying, release))
        original = self.processes[-1]
        stopper = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), "stop", rid, "--timeout", "3"],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.processes.append(stopper)
        try:
            self.assertTrue(self.wait_until(replying.exists), "server did not reach the stop response")
            stopping = json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)
            self.assertEqual(stopping["state"], "stopping")
            starter = subprocess.Popen(
                [sys.executable, str(SCRIPTS / "serve.py"), str(directory), "--no-open"],
                env=self.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.processes.append(starter)
            self.assertFalse(
                self.wait_until(lambda: starter.poll() is not None, timeout=0.6),
                "start reused a service with shutdown pending",
            )
        finally:
            release.touch()

        self.assertEqual(original.wait(timeout=5), 0)
        stopper.wait(timeout=5)
        self.assertTrue(
            self.wait_until(lambda: (serve.probe(info["port"], timeout=0.1) or {}).get("pid") == starter.pid)
        )
        restarted = json.loads(self.cli("serve.py", "stop", rid, "--status").stdout)
        self.assertEqual((restarted["state"], restarted["previousStopId"]), ("active", stopping["stopId"]))

    def test_independent_hook_must_exit_before_no_service_stop_can_complete(self):
        rid = "b0" * 8
        directory = self.review("orphan-hook", rid)
        pid_file, release = self.root / "hook.pid", self.root / "release-hook"
        hook = self.root / "hook.py"
        hook.write_text(
            "import os,time\nfrom pathlib import Path\n"
            f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
            "deadline=time.monotonic()+5\n"
            f"while not Path({str(release)!r}).exists() and time.monotonic()<deadline: time.sleep(.02)\n",
            encoding="utf-8",
        )
        info, _ = self.start_server(directory, fsutil.join_cli([sys.executable, str(hook)]))
        status, _, submitted = self.request(info, "POST", "/api/handoff", {"message": "long hook"}, rid)
        self.assertEqual(status, 200, submitted)
        deadline = time.monotonic() + 5
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(pid_file.exists(), "hook did not start")
        hook_pid = int(pid_file.read_text())
        server_process = next(process for process in self.processes if process.pid == info["pid"])
        server_process.terminate()
        server_process.wait(timeout=5)
        self.assertTrue(ledger.pid_alive(hook_pid))
        try:
            stopped = self.cli("serve.py", "stop", rid, "--timeout", ".1")
            self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
            result = json.loads(stopped.stdout)
            self.assertEqual(result["state"], "incomplete")
            self.assertEqual(result["components"]["hooks"]["error"], "background-hook-running")
            hook_pids = result["components"]["hooks"]["pids"]
            self.assertTrue(hook_pids and all(ledger.pid_alive(pid) for pid in hook_pids), result)
            if os.name != "nt":
                self.assertIn(hook_pid, hook_pids)
            restarted_info, _ = self.start_server(directory)
            stopped = self.cli("serve.py", "stop", rid, "--timeout", ".1")
            self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
            result = json.loads(stopped.stdout)
            self.assertEqual(result["components"]["hooks"]["error"], "background-hook-running")
            hook_pids = result["components"]["hooks"]["pids"]
            self.assertTrue(hook_pids and all(ledger.pid_alive(pid) for pid in hook_pids), result)
            if os.name != "nt":
                self.assertIn(hook_pid, hook_pids)
            self.assertEqual(self.request(restarted_info, "GET", "/api/health")[0], 200)
        finally:
            release.write_text("release")
        deadline = time.monotonic() + 6
        final = None
        while time.monotonic() < deadline:
            final = self.cli("serve.py", "stop", rid, "--timeout", ".2")
            if final.returncode == 0:
                break
            time.sleep(0.05)
        self.assertIsNotNone(final)
        self.assertEqual(final.returncode, 0, final.stdout + final.stderr)
        self.assertEqual(json.loads(final.stdout)["state"], "stopped")

    def test_hook_does_not_execute_if_server_exits_before_registering_it(self):
        rid = "b4" * 8
        directory = self.review("unregistered-hook", rid)
        registering, ran = self.root / "registering", self.root / "ran"
        hook = self.root / "hook.py"
        hook.write_text("import sys\nfrom pathlib import Path\nPath(sys.argv[1]).touch()\n")
        program = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import serve

def hold_registration(*args):
    Path(sys.argv[3]).touch()
    time.sleep(5)

serve.review_stop.hook_started = hold_registration
sys.exit(serve.serve(Path(sys.argv[2]), None, False, False,
                     on_handoff=[sys.executable, sys.argv[4], sys.argv[5]]))
"""
        info, _ = self.start_server(directory, program=program, args=(registering, hook, ran))
        process = self.processes[-1]
        status, _, submitted = self.request(info, "POST", "/api/handoff", {"message": "synthetic hook"}, rid)
        self.assertEqual(status, 200, submitted)
        self.assertTrue(self.wait_until(registering.exists), "hook registration was never reached")
        ran_before_registration = self.wait_until(ran.exists, timeout=0.35)
        process.terminate()
        process.wait(timeout=5)
        self.assertFalse(ran_before_registration or self.wait_until(ran.exists, timeout=0.2))
        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)

    def test_zero_timeout_stops_idle_review(self):
        rid = "b1" * 8
        self.review("idle", rid)
        stopped = self.cli("serve.py", "stop", rid, "--timeout", "0")
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(json.loads(stopped.stdout)["state"], "stopped")

    def test_stop_times_out_while_a_delivery_owns_the_dispatch_lock(self):
        rid = "b2" * 8
        directory = self.review("dispatch-timeout", rid)
        with wakeup.dispatch_lock(directory):
            stopped = self.cli("serve.py", "stop", rid, "--timeout", ".1", timeout=2)
        self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
        state = json.loads(stopped.stdout)
        self.assertEqual(state["state"], "incomplete")
        self.assertEqual(state["components"]["agent"]["error"], "agent-dispatch-timeout")
        retried = self.cli("serve.py", "stop", rid, "--timeout", "2")
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertEqual(json.loads(retried.stdout)["stopId"], state["stopId"])

    def test_stopped_review_rejects_analysis_fork_before_committing_a_round(self):
        rid = "b3" * 8
        directory = self.review("analysis-fork", rid)
        bound = self.cli(
            "wakeup.py", "bind", str(directory), "--adapter", "wait", "--harness", "Claude Code", "--session", "owner"
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        state, _ = analysis_store.start_question(directory, "Synthetic focus", by="fixture")
        aid = state["id"]
        checkpoint = analysis_store.seal_checkpoint(directory, aid)["checkpoints"][-1]["id"]
        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        history_before = analysis_store.load(directory, aid)

        result = self.cli(
            "notes.py",
            "analysis-line",
            str(directory),
            "--analysis",
            aid,
            "--action",
            "fork",
            "--checkpoint",
            checkpoint,
            "--harness",
            "Claude Code",
            "--session",
            "owner",
        )

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("review-stopped", result.stderr)
        self.assertEqual(analysis_store.load(directory, aid), history_before)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_inflight_delivery_is_settled_and_cancelled_before_stop_completes(self):
        desktop = Desktop(self.root / "desktop-inflight.sock")
        desktop.start_hold = threading.Event()
        self.addCleanup(desktop.close)
        rid = "c0" * 8
        directory = self.review("inflight", rid)
        bound = self.cli(
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "codex-desktop",
            "--thread",
            THREAD,
            "--socket",
            str(desktop.path),
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        _state, round_no = analysis_store.start_question(directory, "inflight delivery", by="synthetic")
        binding = json.loads((directory / ".agent-binding.json").read_text())
        payload = {
            "app": "annotation-everything",
            "reviewId": rid,
            "reviewDir": str(directory),
            "bindingId": binding["bindingId"],
            "event": "analysis",
            "seq": round_no,
        }
        delivery = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "wakeup.py"), "deliver", str(directory)],
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.processes.append(delivery)
        delivery.stdin.write(json.dumps(payload))
        delivery.stdin.close()
        history_path = directory / ".agent-deliveries.json"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            history = json.loads(history_path.read_text()) if history_path.exists() else {"items": {}}
            if any(item.get("state") == "sending" for item in history["items"].values()):
                break
            time.sleep(0.03)
        self.assertTrue(any(item.get("state") == "sending" for item in history["items"].values()))
        stopper = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), "stop", rid, "--timeout", "3"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.processes.append(stopper)
        try:
            deadline = time.monotonic() + 1
            while stopper.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIsNone(stopper.poll(), "stop completed while start-turn was still in flight")
        finally:
            desktop.start_hold.set()
        stdout, stderr = stopper.communicate(timeout=8)
        self.assertEqual(stopper.returncode, 0, stdout + stderr)
        self.assertEqual(json.loads(stdout)["state"], "stopped")
        self.assertEqual(len(desktop.cancelled), 1)

    @unittest.skipUnless(_HAS_UNIX_DESKTOP_IPC, "Unix domain socket desktop IPC is POSIX-only")
    def test_direct_delivery_cannot_start_after_cancellation_snapshot(self):
        desktop = Desktop(self.root / "desktop-race.sock")
        self.addCleanup(desktop.close)
        rid = "d0" * 8
        directory = self.review("delivery-race", rid)
        bound = self.cli(
            "wakeup.py",
            "bind",
            str(directory),
            "--adapter",
            "codex-desktop",
            "--thread",
            THREAD,
            "--socket",
            str(desktop.path),
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        _state, round_no = analysis_store.start_question(directory, "delivery race", by="synthetic")
        program = (
            "import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
            "import notes;notes.notify_analysis(Path(sys.argv[2]),"
            "{'rounds':[{'seq':int(sys.argv[3]),'status':'submitted'}]})"
        )
        with wakeup.dispatch_lock(directory):
            delivery = subprocess.Popen(
                [sys.executable, "-c", program, str(SCRIPTS), str(directory), str(round_no)],
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.processes.append(delivery)
            time.sleep(0.2)
            stopper = subprocess.Popen(
                [sys.executable, str(SCRIPTS / "serve.py"), "stop", rid, "--timeout", "3"],
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.processes.append(stopper)
            deadline = time.monotonic() + 1
            while stopper.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIsNone(stopper.poll(), "stop completed before the admitted delivery was settled")
        delivery_out, delivery_err = delivery.communicate(timeout=8)
        stdout, stderr = stopper.communicate(timeout=8)
        self.assertIn(delivery.returncode, (0, 1, 2), delivery_out + delivery_err)
        if delivery.returncode != 0:
            self.assertIn("review-stopped", delivery_err)
        self.assertEqual(stopper.returncode, 0, stdout + stderr)
        self.assertEqual(json.loads(stdout)["state"], "stopped")
        starts = [request for request in desktop.requests if request["method"] == "thread-follower-start-turn"]
        self.assertEqual(
            len(desktop.cancelled),
            len(starts),
            "every direct delivery admitted before cancellation must be confirmed stopped",
        )

    def _start_overview_home(self):
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), "overview", "--no-open"],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.processes.append(proc)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            info = serve.read_home_status()
            if info and info.get("pid") == proc.pid:
                health = serve.probe(info["port"], timeout=0.2)
                if health and health.get("hostKind") == "overview-home":
                    return proc, info, health
            if proc.poll() is not None:
                self.fail(f"overview home exited early: {proc.returncode}")
            time.sleep(0.03)
        self.fail("overview home did not become ready")

    def test_overview_home_stop_all_and_restart_preserves_port_binding_and_claimed_work(self):
        rid1, rid2 = "e1" * 8, "e2" * 8
        d1 = self.review("home-r1", rid1)
        d2 = self.review("home-r2", rid2)

        def cleanup_overview_children() -> None:
            for d in (d1, d2):
                info = serve.read_status(d) or {}
                pid = info.get("pid")
                if type(pid) is int and pid > 0 and ledger.pid_alive(pid):
                    with contextlib.suppress(OSError):
                        os.kill(pid, signal.SIGTERM)

        self.addCleanup(cleanup_overview_children)
        for d, sess in ((d1, "sess-1"), (d2, "sess-2")):
            bound = self.cli(
                "wakeup.py", "bind", str(d), "--adapter", "wait", "--harness", "Claude Code", "--session", sess
            )
            self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        b1_before = json.loads((d1 / ".agent-binding.json").read_text(encoding="utf-8"))["bindingId"]
        b2_before = json.loads((d2 / ".agent-binding.json").read_text(encoding="utf-8"))["bindingId"]

        home_proc, home_info, home_health = self._start_overview_home()
        host_headers = {"X-AE-Host": home_health["hostId"]}
        s1, _, start1 = self.request(
            home_info, "POST", "/api/overview/start", {"reviewId": rid1}, extra_headers=host_headers, timeout=8
        )
        s2, _, start2 = self.request(
            home_info, "POST", "/api/overview/start", {"reviewId": rid2}, extra_headers=host_headers, timeout=8
        )
        self.assertEqual((s1, s2), (200, 200), (start1, start2))
        port1 = int(start1["url"].rstrip("/").rsplit(":", 1)[1])
        port2 = int(start2["url"].rstrip("/").rsplit(":", 1)[1])

        # 提交并领取 r1 批次；停止全部时未完成的停止不会误报已停止，完成并停止后总览仍可列出与重启
        code, _, handed = serve._req(
            port1,
            "POST",
            "/api/handoff",
            {
                "Host": f"127.0.0.1:{port1}",
                "Origin": f"http://127.0.0.1:{port1}",
                "Content-Type": "application/json",
                "X-AE-Review": rid1,
            },
            {"message": "batch 1", "receiverBindingId": b1_before},
        )
        self.assertEqual(code, 200, handed)
        owner_env = {**self.env, "AE_HARNESS": "Claude Code", "AE_SESSION_ID": "sess-1"}
        claimed = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "claim", str(d1)],
            env=owner_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)

        _, _, stopped2 = self.request(
            home_info,
            "POST",
            "/api/overview/stop",
            {"reviewId": rid2, "scope": "all"},
            extra_headers=host_headers,
            timeout=10,
        )
        self.assertEqual(stopped2["state"], "stopped")
        done1 = subprocess.run(
            [sys.executable, str(SCRIPTS / "notes.py"), "done", str(d1), "--seq", "1"],
            env=owner_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(done1.returncode, 0, done1.stdout + done1.stderr)
        _, _, stopped1 = self.request(
            home_info,
            "POST",
            "/api/overview/stop",
            {"reviewId": rid1, "scope": "all"},
            extra_headers=host_headers,
            timeout=10,
        )
        self.assertEqual(stopped1["state"], "stopped")

        # 全部停掉后重开总览首页，应回到同一保留端口并保留两份审阅、专属端口与接收方绑定
        home_proc.terminate()
        home_proc.wait(timeout=5)
        home_proc2, home_info2, home_health2 = self._start_overview_home()
        self.addCleanup(lambda: home_proc2.poll() is None and home_proc2.terminate())
        self.assertEqual(home_info2["port"], home_info["port"])
        self.assertEqual(home_health2["hostId"], home_health["hostId"])

        code, _, listed = self.request(home_info2, "GET", "/api/overview?scope=all")
        self.assertEqual(code, 200)
        by_id = {row["reviewId"]: row for row in listed["reviews"]}
        self.assertEqual({rid1, rid2}, set(by_id))
        self.assertEqual((by_id[rid1]["port"], by_id[rid2]["port"]), (port1, port2))

        host_headers2 = {"X-AE-Host": home_health2["hostId"]}
        code, _, restarted1 = self.request(
            home_info2, "POST", "/api/overview/start", {"reviewId": rid1}, extra_headers=host_headers2, timeout=8
        )
        self.assertEqual(code, 200, restarted1)
        self.assertEqual(int(restarted1["url"].rstrip("/").rsplit(":", 1)[1]), port1)
        self.assertEqual(restarted1["agentDelivery"]["adapter"], "wait")
        self.assertEqual(serve.probe(port1)["receiver"]["bindingId"], b1_before)
        self.assertEqual(json.loads((d1 / ".agent-binding.json").read_text(encoding="utf-8"))["bindingId"], b1_before)
        self.assertEqual(json.loads((d2 / ".agent-binding.json").read_text(encoding="utf-8"))["bindingId"], b2_before)
        restarted_pid = (serve.read_status(d1) or {}).get("pid")
        code, _, stop_after = self.request(
            home_info2,
            "POST",
            "/api/overview/stop",
            {"reviewId": rid1, "scope": "all"},
            extra_headers=host_headers2,
            timeout=10,
        )
        self.assertEqual((code, stop_after.get("state")), (200, "stopped"), stop_after)
        if type(restarted_pid) is int and restarted_pid > 0:
            self.assertTrue(self.wait_until(lambda: not ledger.pid_alive(restarted_pid), timeout=5))

    def test_silent_storage_decision(self):
        rid = "ab" * 8
        directory = self.review("silent", rid)
        origin = "http://127.0.0.1:41001"
        old = {"pageId": "11" * 16, "clientId": "22" * 16}
        page = {"pageId": "33" * 16, "clientId": "44" * 16}
        review_save.BrowserSaves(directory).update(rid, origin, old)
        saves = review_save.BrowserSaves(directory)
        with patch("review_save.time.monotonic", return_value=100) as clock:
            saves.update(rid, origin, page)

            def stop(action=None):
                return saves.protect(rid, "stop", 0, accept=action)

            self.assertEqual(stop()["active"], 1)
            self.assertEqual(stop({"kind": "history", "count": 1})["unseen"], 0)
            self.assertEqual(review_save.registered_pages(directory, rid), {page["pageId"]: (origin, page["clientId"])})
            force = {"kind": "silent", "count": 1}
            clock.return_value = 130
            self.assertEqual(stop(force)["active"], 1)
            clock.return_value = 131
            self.assertEqual(stop(force)["silent"], 1)
            saves.update(rid, origin, page)
            self.assertEqual(stop(force)["active"], 1)
            clock.return_value = 162
            self.assertEqual(stop()["silent"], 1)
            self.assertEqual(stop(force)["accepted"], 1)
            saves.update(rid, origin, {**page, "changed": True})
            clock.return_value = 200
            self.assertEqual(stop()["changed"], 1)
            self.assertEqual(stop(force)["error"], "save-protection-unconfirmed")
            restarted = review_save.BrowserSaves(directory)
            blocked = restarted.protect(rid, "retry", 0, accept=1)
            self.assertEqual((blocked["unseen"], blocked["changed"], blocked["clearable"]), (1, 1, 0))

    def test_unregistered_same_storage_tab_changed_invalidates_open_receipt(self):
        rid = "5a" * 8
        directory = self.review("same-storage-changed", rid)
        saves = review_save.BrowserSaves(directory)
        origin = "http://127.0.0.1:41001"
        tab1 = {"pageId": "1a" * 16, "clientId": "aa" * 16}
        tab2 = {"pageId": "2b" * 16, "clientId": "aa" * 16}
        other = {"pageId": "3c" * 16, "clientId": "bb" * 16}
        saves.update(rid, origin, tab1)
        saves.update(rid, origin, other)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(saves.protect, rid, "stop-1", 2.0)
            self.assertTrue(self.wait_until(lambda: saves.update(rid, origin, tab1) is not None))
            req = saves.update(rid, origin, tab1)
            saves.update(rid, origin, {**tab1, **req, "saved": True})
            # Unregistered tab2 in the same browser storage queues an edit while other has not answered yet.
            reasked = saves.update(rid, origin, {**tab2, "changed": True})
            self.assertIsNotNone(reasked, "changed from an unregistered same-storage tab must revoke its receipt")
            req_other = saves.update(rid, origin, other)
            saves.update(rid, origin, {**other, **req_other, "saved": True})
            # Without a fresh receipt from tab1/tab2's storage, protect must remain unconfirmed.
            outcome = future.result()
        self.assertEqual(outcome.get("error"), "save-protection-unconfirmed")
        self.assertEqual((outcome.get("unconfirmed"), outcome.get("unseen")), (1, 0))

    def test_early_responder_survives_multi_browser_stop_longer_than_five_seconds(self):
        rid = "5b" * 8
        directory = self.review("early-responder", rid)
        saves = review_save.BrowserSaves(directory)
        origin = "http://127.0.0.1:41002"
        page_a = {"pageId": "1a" * 16, "clientId": "aa" * 16}
        page_b = {"pageId": "2b" * 16, "clientId": "bb" * 16}
        fake_now = [100.0]
        with patch.object(review_save.time, "monotonic", side_effect=lambda: fake_now[0]):
            saves.update(rid, origin, page_a)
            saves.update(rid, origin, page_b)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(saves.protect, rid, "stop-long", 5.0)
                self.assertTrue(self.wait_until(lambda: saves.update(rid, origin, page_a) is not None))
                req_a = saves.update(rid, origin, page_a)
                fake_now[0] = 100.2
                saves.update(rid, origin, {**page_a, **req_a, "saved": True})
                fake_now[0] = 106.5
                req_b = saves.update(rid, origin, page_b)
                saves.update(rid, origin, {**page_b, **req_b, "saved": True})
                self.assertIsNone(future.result())
        # Even before stop completion, page_a must still be registered on disk so an abort cannot lose it.
        pages = review_save.registered_pages(directory, rid)
        self.assertIn(page_a["pageId"], pages)
        self.assertIn(page_b["pageId"], pages)

    def test_retry_clears_stale_save_failures_and_preserves_acceptance_idempotency(self):
        rid = "5c" * 8
        directory = self.review("retry-clean", rid)
        stale = {"pageId": "1a" * 16, "clientId": "aa" * 16}
        review_save.BrowserSaves(directory).update(rid, "http://127.0.0.1:41003", stale)

        # Path A: unseen failure -> browser reconnects & fails -> retry must not leak stale not-reconnected cause.
        review_stop.begin(directory)
        review_stop.mark(
            directory,
            "save",
            "incomplete",
            **review_save.unconfirmed("save-protection-unconfirmed", 1, 1),
        )
        self.assertEqual(
            review_stop.public_status(directory)["components"]["save"].get("causes"),
            ["save-protection-not-reconnected"],
        )
        review_stop.begin(directory)
        review_stop.mark(
            directory,
            "save",
            "incomplete",
            **review_save.unconfirmed("save-protection-unconfirmed", 1, 0),
        )
        public = review_stop.public_status(directory)
        self.assertNotIn("causes", public["components"]["save"])
        self.assertEqual((public["components"]["save"]["unconfirmed"], public["components"]["save"]["unseen"]), (1, 0))

        # Path B: acceptance recorded, another component fails, retry stays idempotent and real receipt clears accepted.
        review_stop.start(directory)
        review_stop.begin(directory)
        review_stop.mark(directory, "waiters", "incomplete", "waiter-still-running")
        review_stop._protect_save(directory, time.monotonic() + 2, None, False, accept_unconfirmed=1)
        after_accept = review_stop.load(directory)
        self.assertEqual(after_accept["components"]["save"]["accepted"], 1)
        self.assertEqual(len(after_accept["saveAcceptances"]), 1)
        # Retry without re-passing accept_unconfirmed: save stays settled without duplicating saveAcceptances.
        review_stop.begin(directory)
        review_stop._protect_save(directory, time.monotonic() + 2, None, False, accept_unconfirmed=None)
        retried = review_stop.load(directory)
        self.assertEqual(retried["components"]["save"]["state"], "stopped")
        self.assertEqual(retried["components"]["save"]["accepted"], 1)
        self.assertEqual(len(retried["saveAcceptances"]), 1)
        # A real confirmation in the same stopId clears accepted fields on components.save.
        review_stop.mark(directory, "save", "stopped", protectedAt=review_stop._now())
        confirmed = review_stop.load(directory)
        self.assertNotIn("accepted", confirmed["components"]["save"])
        self.assertNotIn("acceptedAt", confirmed["components"]["save"])
        # public_snapshot projects only whitelisted keys from saveAcceptances.
        snap = review_stop.public_snapshot(
            {
                **confirmed,
                "saveAcceptances": [{"stopId": "s1", "at": "2026-01-01T00:00:00Z", "accepted": 1, "secret": "x"}],
            }
        )
        self.assertEqual(snap["saveAcceptances"], [{"stopId": "s1", "at": "2026-01-01T00:00:00Z", "accepted": 1}])

    def test_http_stop_does_not_accept_unconfirmed_saves_on_first_uncounted_stop(self):
        rid = "5d" * 8
        target = self.review("http-no-first-accept", rid)
        info, _ = self.start_server(target)
        stale = {"pageId": "3c" * 16, "clientId": "4d" * 16}
        self.assertEqual(self.request(info, "POST", "/api/server/save-protection", stale, rid)[0], 200)
        self.processes[0].kill()
        self.processes[0].wait(timeout=5)
        restarted, _ = self.start_server(target)

        # Even if acceptUnconfirmed matches the actual count, an active review has never counted it yet.
        code, _, reply = self.request(
            restarted, "POST", "/api/server/stop", {"timeout": 0.4, "acceptUnconfirmed": 1}, rid, timeout=8
        )
        save = reply["stop"]["components"]["save"]
        self.assertEqual(
            (code, reply["state"], save.get("error"), save.get("accepted"), reply["stop"].get("saveAcceptances") or []),
            (200, "incomplete", "save-protection-unconfirmed", None, []),
            reply,
        )
        self.assertEqual(serve.probe(restarted["port"]).get("reviewId"), rid)

    def test_frontend_save_answered_key_survives_external_stop_and_reports_inflight_edits(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("需要 node 才能执行 viewer_template.html 保存回执逻辑")
        source = (SCRIPTS / "viewer_template.html").read_text(encoding="utf-8")
        start = source.index("// 总览和命令行通过目标服务请求保存回执。")
        end = source.index("// 轮询带回的「最新一批（完整内容）+ 投递状态」签名")
        snippet = source[start:end]
        program = "\n".join(
            [
                "(async()=>{",
                "const RID='1234567890abcdef',PRIVATE=false,K={pending:'p',legacyPending:'lp',failed:'f',rejected:'r'};",
                "const store=new Map();",
                "const localStorage={getItem:k=>store.has(k)?store.get(k):null,setItem:(k,v)=>store.set(k,String(v)),removeItem:k=>store.delete(k)};",
                "const LS={get:(k,d)=>store.has(k)?JSON.parse(store.get(k)):d,set:(k,v)=>{store.set(k,JSON.stringify(v));return true},del:k=>store.delete(k)};",
                "let mode='server',stopSnapshot={state:'active'},queueSnap=null,saveFailures=0,flushing=null,pageQueue=[];",
                "const calls=[],migrateLegacyQueue=()=>{},watchReviewStop=()=>{},doFlush=async()=>true;",
                "const navigator={};",
                "let phase=0;",
                "async function api(method,path,body){",
                "  calls.push(body);",
                "  if(body.changed&&phase===1){phase++;return {reviewId:RID,request:null,active:false}}",
                "  if('saved' in body){",
                "    // Simulate an edit queued while POST {saved:true} is in flight.",
                "    store.set(K.pending,JSON.stringify([{opId:'in-flight'}]));",
                "    return {reviewId:RID,request:null,active:false};",
                "  }",
                "  phase++;",
                "  if(phase===1)return {reviewId:RID,request:{stopId:'stop-1',token:'a'.repeat(32)},active:false};",
                "  if(phase===3)return {reviewId:RID,request:null,active:false};",
                "  return {reviewId:RID,request:null,active:true};",
                "}",
                snippet,
                "savePage={pageId:'1'.repeat(32),clientId:'2'.repeat(32)};savePageCanReadStorage=true;",
                "await reportQueuedChange();",
                "if(!calls.some(c=>c.changed))throw Error('missing initial change notice');",
                "phase=0;calls.length=0;",
                "await pollSavePage();",
                "const afterInFlight=calls.some(c=>c.changed===true);",
                "// Second poll while stopSnapshot is still stale 'active' but server says active:false must keep saveAnsweredKey.",
                "await pollSavePage();",
                "const keptDuringStop=LS.get(saveAnsweredKey,null);",
                "// Third poll after restart (server says active:true) clears saveAnsweredKey.",
                "await pollSavePage();",
                "const clearedAfterRestart=LS.get(saveAnsweredKey,null);",
                "console.log(JSON.stringify({afterInFlight,keptDuringStop,clearedAfterRestart}));",
                "})().catch(e=>{console.error(e);process.exitCode=1});",
            ]
        )
        with tempfile.TemporaryDirectory(prefix="ae-save-js-") as tmp:
            script = Path(tmp) / "run.js"
            script.write_text(program, encoding="utf-8")
            proc = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        result = json.loads(proc.stdout)
        self.assertEqual(
            result,
            {"afterInFlight": True, "keptDuringStop": "stop-1", "clearedAfterRestart": None},
            result,
        )


if __name__ == "__main__":
    unittest.main()
