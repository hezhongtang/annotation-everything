"""通过 CLI 与 HTTP 验证合成保险箱内的审阅。"""

import http.client
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import time
import unittest

import host_isolation
from tests.test_vault_cli import AE, _VaultCLITestCase

host_isolation.require_for_module(__name__)

SCRIPTS = AE.parent / "skill" / "annotation-everything" / "scripts"


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试使用 POSIX 终端")
class VaultReviewTests(_VaultCLITestCase):
    PASSWORD = "synthetic-vault-review-test"
    REVIEW_NAME = "Synthetic vault review marker"

    def unlock(self):
        code, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", self.PASSWORD)])
        self.assertEqual(code, 0, output)

    def cli(self, script, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / script), *map(str, args)],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def make_report(self):
        source = self.root / "inputs" / "Synthetic material.html"
        source.parent.mkdir(exist_ok=True)
        source.write_text(
            '<!doctype html><title>Draft</title><section class="page" data-page="1" '
            'data-key="first-page"><h2>First page</h2><p>Synthetic material</p></section>',
            encoding="utf-8",
        )
        return source

    def build(self, source, directory, *args):
        return self.cli("build_viewer.py", "--report", source, "--out", directory, "--no-scan-skills", *args)

    def start_server(self, *args):
        process = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), *map(str, args), "--no-open"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_server, process)
        output = bytearray()
        port = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            wait = 0.05 if port is not None else max(0, deadline - time.monotonic())
            if select.select([process.stdout], [], [], wait)[0]:
                part = os.read(process.stdout.fileno(), 8192)
                if not part:
                    if port is None:
                        break
                else:
                    output.extend(part)
            if port is None and (match := re.search(rb"http://127\.0\.0\.1:(\d+)/", output)):
                port = int(match.group(1))
            if port is not None:
                try:
                    if self.request(port, "GET", "/api/health")[0] == 200:
                        return process, port
                except OSError:
                    if process.poll() is not None:
                        break
                    time.sleep(0.03)
        self.fail(output.decode(encoding="utf-8", errors="replace"))

    def stop_server(self, process):
        if process.poll() is None:
            process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)

    def request(self, port, method, path, body=None, rid=None, host_id=None):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        if rid:
            headers["X-AE-Review"] = rid
        if host_id:
            headers["X-AE-Host"] = host_id
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def assert_no_external_trace(self, *markers):
        excluded = (self.mount, self.home / "vault.sparsebundle")
        for path in self.home.rglob("*"):
            if any(path.is_relative_to(root) for root in excluded):
                continue  # fake 后端的模拟卷内容不属于卷外文件。
            with self.subTest(path=path.relative_to(self.home)):
                for marker in markers:
                    self.assertNotIn(marker, str(path.relative_to(self.home)))
                    if path.is_file():
                        self.assertNotIn(marker.encode(), path.read_bytes())

    def test_private_review_checks_sections_on_build_and_rebuild(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_report()
        directory = self.mount / "synthetic-section-review"
        section = "Synthetic private section"
        source.write_text(
            source.read_text(encoding="utf-8").replace(
                "<section",
                f'<a data-range-start="first-page" data-range-end="first-page">'
                f'<span class="toc-label">{section}</span></a><section',
            ),
            encoding="utf-8",
        )
        result = self.build(source, directory, "--expect-section", section)
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest_file = directory / "review.json"
        before = manifest_file.read_bytes()
        manifest = json.loads(before)
        self.assertEqual(manifest["build"]["sectionCheck"], {"names": [section]})
        self.assertEqual(manifest["pages"][0]["section"], section)
        inside = (directory / manifest["sources"]["report"]).resolve()
        self.assertTrue(inside.is_relative_to(self.mount / "materials"))
        original = inside.read_text(encoding="utf-8")
        inside.write_text(original.replace(section, "Changed section"), encoding="utf-8")
        rejected = self.cli("build_viewer.py", "--rebuild", directory)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(section, rejected.stderr)
        self.assertEqual(manifest_file.read_bytes(), before)
        inside.write_text(original, encoding="utf-8")
        rebuilt = self.cli("build_viewer.py", "--rebuild", directory)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr)
        self.assertEqual(json.loads(manifest_file.read_bytes())["sections"], manifest["sections"])
        self.assert_no_external_trace(section, manifest["reviewId"])

    def test_new_review_copies_material_and_registers_only_inside_the_vault(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_report()
        artwork = source.parent / "art"
        artwork.mkdir()
        (artwork / "pixel.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>', encoding="utf-8"
        )
        (artwork / "review.css").write_text(
            ".page { background-image: url(pixel.svg); color: rgb(1, 2, 3) }", encoding="utf-8"
        )
        source.write_text(
            source.read_text(encoding="utf-8").replace(
                "<section", f'<link rel="stylesheet" href="{artwork / "review.css"}"><section'
            ),
            encoding="utf-8",
        )
        directory = self.mount / "synthetic-private-review"

        build = self.build(source, directory, "--name", self.REVIEW_NAME)

        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
        self.assertIn("保险箱外的原件可以删除", build.stderr)
        manifest = json.loads((directory / "review.json").read_bytes())
        report = directory / manifest["sources"]["report"]
        self.assertTrue(report.resolve().is_relative_to(self.mount / "materials"))
        self.assertEqual(report.read_bytes(), source.read_bytes())
        shutil.rmtree(source.parent)
        rebuilt = self.cli("build_viewer.py", "--rebuild", directory)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
        page = (directory / "index.html").read_text(encoding="utf-8")
        self.assertIn("rgb(1, 2, 3)", page)
        self.assertIn("data:image/svg+xml;base64,", page)

        shown = self.cli("notes.py", "show", manifest["reviewId"], "--json")
        self.assertEqual(shown.returncode, 0, shown.stdout + shown.stderr)
        normal_ledger = (self.home / "reviews.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(normal_ledger)["reviews"], {})
        for token in (manifest["reviewId"], str(directory), self.REVIEW_NAME):
            self.assertNotIn(token, normal_ledger)

    def test_review_handoff_and_lock_through_cli_and_http(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_report()
        external_before = source.read_text(encoding="utf-8")
        directory = self.mount / "synthetic-private-review"
        built = self.build(source, directory, "--name", self.REVIEW_NAME)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        manifest = json.loads((directory / "review.json").read_bytes())
        rid = manifest["reviewId"]
        vault_report = (directory / manifest["sources"]["report"]).resolve()
        self.assertTrue(vault_report.is_relative_to(self.mount / "materials"))

        bound = self.cli("wakeup.py", "bind", rid, "--adapter", "wait", "--harness", "synthetic", "--session", "sess-1")
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        process, port = self.start_server(rid)
        status, health = self.request(port, "GET", "/api/health")
        self.assertEqual(status, 200, health)
        binding_id = health["receiver"]["bindingId"]

        status, created = self.request(port, "POST", "/api/notes", {"page": 1, "text": "Synthetic edit"}, rid)
        self.assertEqual(status, 201, created)
        status, submitted = self.request(
            port, "POST", "/api/handoff", {"message": "Synthetic handoff", "receiverBindingId": binding_id}, rid
        )
        self.assertEqual(status, 200, submitted)
        shown_text = self.cli("notes.py", "show", rid)
        self.assertEqual(shown_text.returncode, 0, shown_text.stdout + shown_text.stderr)
        self.assertIn(str(vault_report), shown_text.stdout)
        self.assertNotIn(str(source), shown_text.stdout)

        claimed = self.cli("notes.py", "claim", rid, "--harness", "synthetic", "--session", "sess-1")
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)
        self.assertTrue(json.loads(claimed.stdout)["claimed"])
        vault_report.write_text(
            vault_report.read_text(encoding="utf-8").replace("Synthetic material", "Revised inside vault"),
            encoding="utf-8",
        )
        self.assertEqual(source.read_text(encoding="utf-8"), external_before)
        rebuilt = self.cli("build_viewer.py", "--rebuild", directory)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
        self.assertIn("Revised inside vault", (directory / "index.html").read_text(encoding="utf-8"))

        resolved = self.cli(
            "notes.py",
            "resolve",
            rid,
            created["note"]["id"],
            "--note",
            "Synthetic response",
            "--harness",
            "synthetic",
            "--session",
            "sess-1",
        )
        self.assertEqual(resolved.returncode, 0, resolved.stdout + resolved.stderr)
        done = self.cli(
            "notes.py",
            "done",
            rid,
            "--seq",
            "1",
            "--summary",
            "Edited in vault",
            "--harness",
            "synthetic",
            "--session",
            "sess-1",
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        status, handoff_state = self.request(port, "GET", "/api/handoff", rid=rid)
        self.assertEqual(status, 200, handoff_state)
        self.assertEqual(handoff_state["latest"]["status"], "done")
        self.assert_no_external_trace(rid, directory.name, str(directory), self.REVIEW_NAME)

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        self.assertEqual(process.wait(timeout=5), 0)
        self.assert_status(exists=True, unlocked=False)
        self.assert_no_external_trace(rid, directory.name, str(directory), self.REVIEW_NAME)
        for command in ("claim", "wait", "ensure-wait", "show"):
            with self.subTest(command=command):
                result = self.cli("notes.py", command, directory)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("vault-locked: 保险箱已上锁，请审阅人解锁", result.stderr)
        locked_wakeup = self.cli("wakeup.py", "status", directory)
        self.assertEqual(locked_wakeup.returncode, 2, locked_wakeup.stdout + locked_wakeup.stderr)
        self.assertIn("vault-locked: 保险箱已上锁，请审阅人解锁", locked_wakeup.stderr)
        for key in (rid, "0000000000000000"):
            missing = self.cli("notes.py", "show", key)
            self.assertEqual(missing.returncode, 2, missing.stdout + missing.stderr)
            self.assertIn("若它在保险箱中，请审阅人先解锁", missing.stderr)
            self.assertNotIn("vault-locked", missing.stderr)

        self.unlock()
        found = self.cli("notes.py", "show", rid, "--json", "--all")
        self.assertEqual(found.returncode, 0, found.stdout + found.stderr)
        self.assertEqual(json.loads(found.stdout)["notes"][0]["status"], "resolved")
        restarted, restarted_port = self.start_server(rid)
        self.assertEqual(restarted_port, port)
        locked_again = self.run_ae("vault", "lock")
        self.assertEqual(locked_again.returncode, 0, locked_again.stderr)
        self.assertEqual(restarted.wait(timeout=5), 0)

    def test_overview_start_and_reserved_ports_leave_no_external_trace(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        directory = self.mount / "synthetic-private-overview"
        source = self.make_report()
        build = self.build(source, directory, "--name", self.REVIEW_NAME)
        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
        rid = json.loads((directory / "review.json").read_bytes())["reviewId"]
        registry = json.loads((self.home / "reviews.json").read_bytes())
        self.assertEqual(registry["reviews"], {})
        first, last = registry["vault"]["portRange"]
        ordinary = self.root / "ordinary-review"
        built = self.build(source, ordinary)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        _, overview_port = self.start_server("overview", "--port", first, "--debug")
        self.assertNotIn(overview_port, range(first, last + 1))
        _, health = self.request(overview_port, "GET", "/api/health")

        status, started = self.request(
            overview_port, "POST", "/api/overview/start", {"reviewId": rid}, host_id=health["hostId"]
        )
        self.addCleanup(self.run_ae, "vault", "lock")
        self.assertEqual(status, 200, started)
        self.assertIn(int(started["url"].split(":")[-1].strip("/")), range(first, last + 1))
        self.assert_no_external_trace(rid, directory.name, self.REVIEW_NAME)

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        rejected = self.cli("serve.py", ordinary, "--claim-port", first, "--no-open")
        self.assertEqual(rejected.returncode, 2, rejected.stdout + rejected.stderr)
        _, temporary = self.start_server(ordinary, "--port", first)
        self.assertNotIn(temporary, range(first, last + 1))
        self.assert_no_external_trace(rid, directory.name, self.REVIEW_NAME)
        with socket.socket() as connection:
            self.assertNotEqual(connection.connect_ex(("127.0.0.1", first)), 0)

    def test_lock_refuses_to_detach_until_the_claimed_batch_stops(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_report()
        busy_dir = self.mount / "synthetic-private-incomplete"
        idle_dir = self.mount / "synthetic-private-idle"
        self.assertEqual(self.build(source, busy_dir, "--name", self.REVIEW_NAME).returncode, 0)
        self.assertEqual(self.build(source, idle_dir, "--name", "Synthetic idle review").returncode, 0)
        busy_rid = json.loads((busy_dir / "review.json").read_bytes())["reviewId"]
        idle_rid = json.loads((idle_dir / "review.json").read_bytes())["reviewId"]
        busy_process, busy_port = self.start_server(busy_rid)
        idle_process, _ = self.start_server(idle_rid)
        status, body = self.request(busy_port, "POST", "/api/notes", {"page": 1, "text": "Synthetic edit"}, busy_rid)
        self.assertEqual(status, 201, body)
        status, body = self.request(busy_port, "POST", "/api/handoff", {"message": "Work in progress"}, busy_rid)
        self.assertEqual(status, 200, body)
        claimed = self.cli("notes.py", "claim", busy_rid)
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)
        self.assertTrue(json.loads(claimed.stdout)["claimed"])

        refused = self.run_ae("vault", "lock")

        self.assertNotEqual(refused.returncode, 0, refused.stdout + refused.stderr)
        self.assertIn("未能上锁", refused.stderr)
        self.assertIn(self.REVIEW_NAME, refused.stderr)
        self.assertIn("Agent 工作", refused.stderr)
        self.assertEqual(idle_process.wait(timeout=5), 0)
        self.assertIsNone(busy_process.poll())
        self.assert_status(exists=True, unlocked=True)

        refused_en = self.run_ae("--locale", "en", "vault", "lock")
        self.assertNotEqual(refused_en.returncode, 0, refused_en.stdout + refused_en.stderr)
        self.assertIn("Could not lock the vault", refused_en.stderr)
        self.assertIn(self.REVIEW_NAME, refused_en.stderr)
        self.assertIn("Agent work", refused_en.stderr)

    def test_private_waiters_require_their_own_registered_directory(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        original = self.mount / "private-original"
        copy = self.mount / "private-copy"
        result = self.build(self.make_report(), original)
        self.assertEqual(result.returncode, 0, result.stderr)
        shutil.copytree(original, copy)
        manifest_file = copy / "review.json"
        manifest = json.loads(manifest_file.read_bytes())
        rid = manifest["reviewId"]
        identity = ("--harness", "synthetic", "--session", "copy-session")
        bound = self.cli("wakeup.py", "bind", copy, "--adapter", "wait", *identity)
        self.assertEqual(bound.returncode, 0, bound.stderr)
        for review_id in (rid, "invalid"):
            manifest["reviewId"] = review_id
            manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
            for command in ("wait", "ensure-wait"):
                with self.subTest(command=command, review_id=review_id):
                    refused = self.cli("notes.py", command, copy, "--timeout", "1", *identity)
                    self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                    self.assertIn("wait-registration-failed", refused.stderr)
                    self.assertFalse(list(copy.glob(".annotation-wait.*.json")))
                    entries = json.loads((self.mount / "reviews.json").read_bytes())["reviews"]
                    self.assertEqual(entries[rid]["dir"], str(original))

    def test_lock_stops_multiple_reviews_and_waiters_and_keeps_unlocked_when_volume_is_busy(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_report()
        first_dir = self.mount / "synthetic-busy-one"
        second_dir = self.mount / "synthetic-busy-two"
        self.assertEqual(self.build(source, first_dir, "--name", "Private Busy One").returncode, 0)
        self.assertEqual(self.build(source, second_dir, "--name", "Private Busy Two").returncode, 0)
        first_rid = json.loads((first_dir / "review.json").read_bytes())["reviewId"]
        second_rid = json.loads((second_dir / "review.json").read_bytes())["reviewId"]

        first_proc, _ = self.start_server(first_rid)
        second_proc, _ = self.start_server(second_rid)
        identity = ("--harness", "synthetic", "--session", "vault-listener")
        bound = self.cli("wakeup.py", "bind", second_rid, "--adapter", "wait", *identity)
        self.assertEqual(bound.returncode, 0, bound.stderr)
        listener = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "notes.py"), "ensure-wait", second_rid, "--timeout", "30", *identity],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_server, listener)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not list(second_dir.glob(".annotation-wait.*.json")):
            if listener.poll() is not None:
                self.fail(listener.communicate()[1].decode("utf-8", errors="replace"))
            time.sleep(0.03)
        self.assertTrue(list(second_dir.glob(".annotation-wait.*.json")), "listener marker was not created")
        waiter = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "notes.py"), "wait", first_rid, "--timeout", "30"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_server, waiter)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not list(first_dir.glob(".annotation-wait.*.json")):
            if waiter.poll() is not None:
                self.fail(waiter.communicate()[1].decode("utf-8", errors="replace"))
            time.sleep(0.03)
        self.assertTrue(list(first_dir.glob(".annotation-wait.*.json")), "waiter marker was not created")

        self.env["AE_VAULT_FAKE_BUSY"] = "1"
        busy = self.run_ae("vault", "lock")
        self.assertNotEqual(busy.returncode, 0, busy.stdout + busy.stderr)
        self.assertIn("未能上锁", busy.stderr)
        self.assertIn("占用", busy.stderr)
        self.assertEqual(first_proc.wait(timeout=5), 0)
        self.assertEqual(second_proc.wait(timeout=5), 0)
        self.assertEqual(waiter.wait(timeout=5), 4)
        self.assertEqual(listener.wait(timeout=5), 4)
        self.assert_status(exists=True, unlocked=True)

        self.env["AE_VAULT_FAKE_BUSY"] = "0"
        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        self.assert_status(exists=True, unlocked=False)

    def test_refuses_private_registration_when_original_material_is_missing_or_outside_vault(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        vault_ledger = self.mount / "reviews.json"

        missing_build = self.build(self.root / "inputs" / "does-not-exist.html", self.mount / "missing-src")
        self.assertNotEqual(missing_build.returncode, 0, missing_build.stdout + missing_build.stderr)
        self.assertFalse(vault_ledger.exists())

        source = self.make_report()
        ordinary = self.root / "ordinary-source-review"
        built = self.build(source, ordinary, "--name", "Ordinary outside")
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)

        copied_outside = self.mount / "copied-outside-review"
        shutil.copytree(ordinary, copied_outside)
        for cmd in (
            ("build_viewer.py", "--rebuild", copied_outside),
            ("serve.py", copied_outside, "--no-open"),
            ("notes.py", "show", copied_outside),
        ):
            with self.subTest(case="outside-source", cmd=cmd[0]):
                result = self.cli(*cmd)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                if cmd[0] != "build_viewer.py":
                    self.assertIn("material-missing", result.stderr)
                entries = json.loads(vault_ledger.read_bytes())["reviews"] if vault_ledger.exists() else {}
                self.assertEqual(entries, {})

        deleted_inside = self.mount / "deleted-inside-review"
        shutil.copytree(ordinary, deleted_inside)
        manifest = json.loads((deleted_inside / "review.json").read_bytes())
        manifest["sources"] = {"report": "../materials/gone.html", "script": None}
        manifest["sourcesAbs"] = {"report": str(self.mount / "materials" / "gone.html"), "script": None}
        (deleted_inside / "review.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        for cmd in (
            ("build_viewer.py", "--rebuild", deleted_inside),
            ("serve.py", deleted_inside, "--no-open"),
            ("notes.py", "show", deleted_inside),
        ):
            with self.subTest(case="missing-in-vault", cmd=cmd[0]):
                result = self.cli(*cmd)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                if cmd[0] != "build_viewer.py":
                    self.assertIn("material-missing", result.stderr)
                entries = json.loads(vault_ledger.read_bytes())["reviews"] if vault_ledger.exists() else {}
                self.assertEqual(entries, {})

    def test_in_vault_original_and_symlinked_external_parent_build_cleanly(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        in_vault_doc = self.mount / "docs" / "already-inside.html"
        in_vault_doc.parent.mkdir(parents=True)
        in_vault_doc.write_text(
            '<!doctype html><title>Inside</title><section class="page" data-page="1" '
            'data-key="p1"><h2>Inside</h2><p>Original inside vault</p></section>',
            encoding="utf-8",
        )
        inside_dir = self.mount / "already-inside-review"
        built_inside = self.build(in_vault_doc, inside_dir, "--name", "Already inside")
        self.assertEqual(built_inside.returncode, 0, built_inside.stdout + built_inside.stderr)
        self.assertNotIn("保险箱外的原件可以删除", built_inside.stderr)
        inside_manifest = json.loads((inside_dir / "review.json").read_bytes())
        self.assertEqual((inside_dir / inside_manifest["sources"]["report"]).resolve(), in_vault_doc.resolve())

        real_dir = self.root / "real-external"
        real_dir.mkdir()
        (real_dir / "style.css").write_text(".page { color: rgb(4, 5, 6); }", encoding="utf-8")
        (real_dir / "report.html").write_text(
            '<!doctype html><title>Sym</title><link rel="stylesheet" href="style.css">'
            '<section class="page" data-page="1" data-key="p1"><h2>Sym</h2></section>',
            encoding="utf-8",
        )
        link_dir = self.root / "symlink-external"
        link_dir.symlink_to(real_dir)
        sym_dir = self.mount / "symlink-parent-review"
        built_sym = self.build(link_dir / "report.html", sym_dir, "--name", "Symlink parent")
        self.assertEqual(built_sym.returncode, 0, built_sym.stdout + built_sym.stderr)
        self.assertIn("rgb(4, 5, 6)", (sym_dir / "index.html").read_text(encoding="utf-8"))

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        rebuilt_locked = self.cli("build_viewer.py", "--rebuild", inside_dir)
        self.assertNotEqual(rebuilt_locked.returncode, 0, rebuilt_locked.stdout + rebuilt_locked.stderr)
        self.assertIn("保险箱已上锁，请审阅人解锁", rebuilt_locked.stderr)

    def test_vault_port_exhaustion_list_forget_and_english_errors(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        registry_path = self.home / "reviews.json"
        registry = json.loads(registry_path.read_bytes())
        first, _last = registry["vault"]["portRange"]
        registry["vault"]["portRange"] = [first, first]
        registry_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        source = self.make_report()
        ordinary = self.root / "ordinary-listed"
        self.assertEqual(self.build(source, ordinary, "--name", "Ordinary listed").returncode, 0)
        ordinary_rid = json.loads((ordinary / "review.json").read_bytes())["reviewId"]

        first_private = self.mount / "private-port-one"
        second_private = self.mount / "private-port-two"
        self.assertEqual(self.build(source, first_private, "--name", "Private One").returncode, 0)
        self.assertEqual(self.build(source, second_private, "--name", "Private Two").returncode, 0)
        first_rid = json.loads((first_private / "review.json").read_bytes())["reviewId"]
        second_rid = json.loads((second_private / "review.json").read_bytes())["reviewId"]

        listed_unlocked = self.cli("serve.py", "list", "--json")
        self.assertEqual(listed_unlocked.returncode, 0, listed_unlocked.stdout + listed_unlocked.stderr)
        listed_ids = {row["reviewId"] for row in json.loads(listed_unlocked.stdout)["reviews"]}
        self.assertEqual(listed_ids, {ordinary_rid, first_rid, second_rid})

        process, port = self.start_server(first_rid)
        self.assertEqual(port, first)
        refused = self.cli("serve.py", "forget", first_rid)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("forget-active", refused.stderr)
        self.assertIsNone(process.poll())
        self.assertIn(first_rid, json.loads((self.mount / "reviews.json").read_bytes())["reviews"])
        manifest_file = first_private / "review.json"
        status_file = first_private / ".annotation-server.json"
        original_manifest, original_status = manifest_file.read_bytes(), status_file.read_bytes()
        try:
            for manifest, status in (
                (b"{", original_status),
                (original_manifest, b"{}"),
                (original_manifest, json.dumps({"pid": 2**100}).encode()),
            ):
                manifest_file.write_bytes(manifest)
                status_file.write_bytes(status)
                refused = self.cli("serve.py", "forget", first_rid)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("forget-active", refused.stderr)
                self.assertNotIn("Traceback", refused.stderr)
                self.assertIn(first_rid, json.loads((self.mount / "reviews.json").read_bytes())["reviews"])
        finally:
            manifest_file.write_bytes(original_manifest)
            status_file.write_bytes(original_status)
        stopped = self.cli("serve.py", "stop", first_rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(process.wait(timeout=5), 0)

        waiter = first_private / f".annotation-wait.{os.getpid()}.json"
        waiter.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        try:
            manifest_file.write_text(json.dumps({"reviewId": second_rid}), encoding="utf-8")
            refused = self.cli("serve.py", "forget", first_rid)
            self.assertIn("forget-active", refused.stderr)
        finally:
            waiter.unlink(missing_ok=True)
            manifest_file.write_bytes(original_manifest)

        exhausted_zh = self.cli("serve.py", second_rid, "--no-open")
        self.assertEqual(exhausted_zh.returncode, 2, exhausted_zh.stdout + exhausted_zh.stderr)
        self.assertIn("review-ports-exhausted", exhausted_zh.stderr)
        self.assertIn("保险箱的专属端口已用完", exhausted_zh.stderr)

        exhausted_en = self.cli("serve.py", "--locale", "en", second_rid, "--no-open")
        self.assertEqual(exhausted_en.returncode, 2, exhausted_en.stdout + exhausted_en.stderr)
        self.assertIn("review-ports-exhausted", exhausted_en.stderr)
        self.assertIn("The vault has no dedicated ports left", exhausted_en.stderr)

        forgotten = self.cli("serve.py", "forget", first_rid)
        self.assertEqual(forgotten.returncode, 0, forgotten.stdout + forgotten.stderr)
        process2, port2 = self.start_server(second_rid)
        self.assertEqual(port2, first)
        self.assert_no_external_trace(first_rid, second_rid, "Private One", "Private Two")

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        self.assertEqual(process2.wait(timeout=5), 0)

        listed_locked = self.cli("serve.py", "list", "--json")
        self.assertEqual(listed_locked.returncode, 0, listed_locked.stdout + listed_locked.stderr)
        self.assertEqual([row["reviewId"] for row in json.loads(listed_locked.stdout)["reviews"]], [ordinary_rid])

        en_locked = self.cli("notes.py", "show", second_private, "--locale", "en")
        self.assertEqual(en_locked.returncode, 2, en_locked.stdout + en_locked.stderr)
        self.assertIn("vault-locked: The vault is locked. Ask the reviewer to unlock it.", en_locked.stderr)

        en_missing = self.cli("notes.py", "show", second_rid, "--locale", "en")
        self.assertEqual(en_missing.returncode, 2, en_missing.stdout + en_missing.stderr)
        self.assertIn("If the review is in the vault, ask the reviewer to unlock it first.", en_missing.stderr)
        self.assertNotIn("vault-locked", en_missing.stderr)
