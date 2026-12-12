"""保险箱闲置自动上锁守护进程与 ae.py doctor 保险箱检查测试（合成数据）。"""

from __future__ import annotations

import http.client
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
AE = ROOT / "ae.py"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SCRIPTS))

import host_isolation  # noqa: E402

host_isolation.require_for_module(__name__)

_IMPORT_HOME = tempfile.TemporaryDirectory(prefix="ae-vault-daemon-import-")
os.environ["AE_HOME"] = _IMPORT_HOME.name

from tests.test_vault_cli import _VaultCLITestCase  # noqa: E402
import ae  # noqa: E402
import ledger  # noqa: E402
import vault  # noqa: E402
import vault_daemon  # noqa: E402


def _wait_until(predicate, *, timeout=5.0, interval=0.03):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试需要 POSIX")
class _VaultDaemonBase(_VaultCLITestCase):
    PASSWORD = "synthetic-vault-daemon-secret"
    REVIEW_NAME = "Synthetic Private Daemon Review"

    def setUp(self):
        super().setUp()
        self.addCleanup(self._stop_daemon_if_running)

    def _stop_daemon_if_running(self):
        vault_daemon.retire(self.home)
        vault_daemon.stop(self.home)

    def unlock_cli(self):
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

    def build_private_review(self, name="synthetic-private-review"):
        source = self.make_report()
        directory = self.mount / name
        built = self.cli(
            "build_viewer.py", "--report", source, "--out", directory, "--no-scan-skills", "--name", self.REVIEW_NAME
        )
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        rid = json.loads((directory / "review.json").read_bytes())["reviewId"]
        return directory, rid

    def request(self, port, method, path, body=None, rid=None):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        if rid:
            headers["X-AE-Review"] = rid
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def start_server(self, *args):
        process = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), *map(str, args), "--no-open"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(self._stop_server, process)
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

    def _stop_server(self, process):
        if process.poll() is None:
            process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)

    def assert_no_external_trace(self, *markers):
        excluded = (self.mount, self.home / "vault.sparsebundle")
        for path in self.home.rglob("*"):
            if any(path.is_relative_to(root) for root in excluded):
                continue
            with self.subTest(path=path.relative_to(self.home)):
                for marker in markers:
                    self.assertNotIn(marker, str(path.relative_to(self.home)))
                    if path.is_file():
                        self.assertNotIn(marker.encode(), path.read_bytes())


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试需要 POSIX")
class VaultConfigAndStatusTests(_VaultDaemonBase):
    def test_default_idle_timeout_is_30_minutes_without_creating_storage(self):
        cfg = self.run_ae("vault", "config", "--json")
        self.assertEqual(cfg.returncode, 0, cfg.stdout + cfg.stderr)
        self.assertEqual(json.loads(cfg.stdout), {"idleTimeoutMinutes": 30, "idleTimeoutSeconds": 1800})
        self.assertFalse(self.home.exists())

        status = self.run_ae("vault", "status", "--json")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        payload = json.loads(status.stdout)
        self.assertEqual(payload["exists"], False)
        self.assertEqual(payload["unlocked"], False)
        self.assertEqual(payload["idleTimeoutMinutes"], 30)
        self.assertEqual(payload["idleTimeoutSeconds"], 1800)
        self.assertEqual(payload["daemon"], {"running": False, "pid": None, "unlockedAt": None})
        self.assertFalse(self.home.exists())

        text_zh = self.run_ae("vault", "status")
        self.assertEqual(text_zh.returncode, 0, text_zh.stderr)
        self.assertIn("30 分钟", text_zh.stdout)

        text_en = self.run_ae("--locale", "en", "vault", "status")
        self.assertEqual(text_en.returncode, 0, text_en.stderr)
        self.assertIn("30 minutes", text_en.stdout)

    def test_config_updates_idle_timeout_and_rejects_invalid_values(self):
        saved = self.run_ae("vault", "config", "--idle-timeout", "15")
        self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        self.assertIn("15 分钟", saved.stdout)

        config_file = self.home / "vault-config.json"
        self.assertTrue(config_file.is_file())
        self.assertEqual(config_file.stat().st_mode & 0o077, 0)
        self.assertEqual(json.loads(config_file.read_text(encoding="utf-8")), {"version": 1, "idleTimeoutSeconds": 900})

        status = self.run_ae("vault", "status", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        payload = json.loads(status.stdout)
        self.assertEqual(payload["idleTimeoutMinutes"], 15)
        self.assertEqual(payload["idleTimeoutSeconds"], 900)

        saved_en = self.run_ae("--locale", "en", "vault", "config", "--idle-timeout", "1", "--json")
        self.assertEqual(saved_en.returncode, 0, saved_en.stdout + saved_en.stderr)
        self.assertEqual(json.loads(saved_en.stdout), {"idleTimeoutMinutes": 1, "idleTimeoutSeconds": 60})
        text_en = self.run_ae("--locale", "en", "vault", "status")
        self.assertEqual(text_en.returncode, 0, text_en.stderr)
        self.assertIn("1 minute", text_en.stdout)

        for bad in ("0", "abc", "1.5", "999999"):
            with self.subTest(bad=bad):
                res = self.run_ae("vault", "config", "--idle-timeout", bad)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("正整数", res.stderr)
                res_en = self.run_ae("--locale", "en", "vault", "config", "--idle-timeout", bad)
                self.assertNotEqual(res_en.returncode, 0)
                self.assertIn("positive integer", res_en.stderr)


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试需要 POSIX")
class VaultDaemonLifecycleTests(_VaultDaemonBase):
    def test_unsafe_daemon_lock_aborts_unlock_without_touching_linked_file(self):
        self.create_vault(self.PASSWORD)
        other = self.root / "synthetic-preserve"
        other.write_bytes(b"original")
        other.chmod(0o600)
        os.link(other, self.home / ".vault-daemon.lock")
        code, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", self.PASSWORD)])
        self.assertNotEqual(code, 0, output)
        self.assertIn("守护进程未能启动", output)
        self.assert_status(exists=True, unlocked=False)
        self.assertEqual(other.read_bytes(), b"original")
        self.assertFalse((self.home / ".vault-daemon.json").exists())

    def test_busy_volume_during_failed_daemon_start_warns_it_may_still_be_unlocked(self):
        self.create_vault(self.PASSWORD)
        (self.home / ".vault-daemon.lock").mkdir()
        self.env["AE_VAULT_FAKE_BUSY"] = "1"
        code, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", self.PASSWORD)])
        self.assertNotEqual(code, 0, output)
        self.assertIn("可能仍处于解锁状态", output)
        self.assert_status(exists=True, unlocked=True)

    def test_unrelated_lock_holder_is_never_signalled(self):
        import fcntl
        from unittest.mock import patch

        self.home.mkdir()
        with (self.home / ".vault-daemon.lock").open("wb") as handle:
            handle.write(b"123456\n")
            handle.flush()
            fcntl.flock(handle, fcntl.LOCK_EX)
            with patch.object(os, "kill") as kill:
                self.assertFalse(vault_daemon.stop(self.home, timeout=0.01))
                kill.assert_not_called()

    def test_unlock_starts_daemon_and_manual_lock_stops_it_and_cleans_state(self):
        self.create_vault(self.PASSWORD)
        self.unlock_cli()

        state_file = self.home / ".vault-daemon.json"
        self.assertTrue(state_file.is_file(), "解锁后应写入守护进程状态文件")
        self.assertEqual(state_file.stat().st_mode & 0o077, 0)
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(set(state.keys()), {"version", "pid", "unlockedAt", "idleTimeoutSeconds"})
        pid = state["pid"]
        self.assertIsInstance(pid, int)
        self.assertTrue(ledger.pid_alive(pid), "守护进程应在后台存活")
        self.assertEqual(state["idleTimeoutSeconds"], 1800)

        status = self.run_ae("vault", "status", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        payload = json.loads(status.stdout)
        self.assertTrue(payload["unlocked"])
        self.assertTrue(payload["daemon"]["running"])
        self.assertEqual(payload["daemon"]["pid"], pid)

        text_zh = self.run_ae("vault", "status")
        self.assertEqual(text_zh.returncode, 0, text_zh.stderr)
        self.assertIn(f"PID {pid}", text_zh.stdout)

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stdout + locked.stderr)
        self.assertTrue(_wait_until(lambda: not ledger.pid_alive(pid)), "手动上锁后守护进程应退出")
        self.assertFalse(state_file.exists(), "手动上锁后状态文件应清理")

    def test_direct_vault_unlock_starts_daemon_and_external_detach_exits_cleanly(self):
        from unittest.mock import patch

        self.create_vault(self.PASSWORD)
        env = {**self.env, "AE_VAULT_POLL_INTERVAL_SECONDS": "0.05"}
        with patch.dict(os.environ, env, clear=False):
            box = vault.Vault(self.home)
            st = box.unlock(self.PASSWORD)
            self.assertTrue(st.unlocked)
            state_file = self.home / ".vault-daemon.json"
            self.assertTrue(state_file.is_file(), "直接调用 Vault.unlock 也应启动守护进程")
            pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
            self.assertTrue(ledger.pid_alive(pid))

            # 模拟卷被外部直接卸载（绕过 box.lock）
            self.mount.rename(self.home / "vault.sparsebundle" / "contents")
            self.assertTrue(_wait_until(lambda: not ledger.pid_alive(pid)), "外部卸载后守护进程应自动退出")
            self.assertTrue(_wait_until(lambda: not state_file.exists()), "外部卸载后状态文件应自动清理")


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试需要 POSIX")
class VaultIdleAutoLockTests(_VaultDaemonBase):
    def _is_locked(self) -> bool:
        res = self.run_ae("vault", "status", "--json")
        return res.returncode == 0 and json.loads(res.stdout)["unlocked"] is False

    def test_idle_lock_rechecks_activity_before_stopping_running_services(self):
        from unittest.mock import patch
        import vault_reviews

        self.create_vault(self.PASSWORD)
        self.unlock_cli()
        _directory, rid = self.build_private_review()
        proc, port = self.start_server(rid)
        with patch.dict(os.environ, self.env):
            box = vault.Vault(self.home)
            # 在守护进程初次检查闲置后、取得上锁独占权之前提交并认领。
            self.assertFalse(vault_daemon.private_reviews_activity(self.mount, self.home)[1])
            self.assertEqual(self.request(port, "POST", "/api/notes", {"page": 1, "text": "Late note"}, rid)[0], 201)
            self.assertEqual(self.request(port, "POST", "/api/handoff", {"message": "Late work"}, rid)[0], 200)
            self.assertEqual(self.cli("notes.py", "claim", rid).returncode, 0)
            result = vault_reviews.lock(
                box, still_idle=lambda: not vault_daemon.private_reviews_activity(self.mount, self.home)[1]
            )
            self.assertTrue(result.unlocked)
            self.assertIsNone(proc.poll())
            self.assertEqual(self.request(port, "GET", "/api/health")[0], 200)

    def test_idle_auto_locks_without_activity_and_leaves_no_private_trace(self):
        self.env["AE_VAULT_IDLE_TIMEOUT_SECONDS"] = "1.8"
        self.env["AE_VAULT_POLL_INTERVAL_SECONDS"] = "0.05"
        self.create_vault(self.PASSWORD)
        self.unlock_cli()

        state_file = self.home / ".vault-daemon.json"
        pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
        directory, rid = self.build_private_review("synthetic-idle-review")
        proc, _port = self.start_server(rid)

        # 解锁期间检查 AE_HOME 卷外文件（包括守护进程状态文件）绝不含隐私审阅信息
        self.assert_no_external_trace(rid, directory.name, self.REVIEW_NAME)
        self.assertTrue(_wait_until(self._is_locked, timeout=6.0), "无活动超过闲置时长后应自动上锁")
        self.assertEqual(proc.wait(timeout=5), 0, "自动上锁应先停止运行中的隐私审阅")
        self.assertTrue(_wait_until(lambda: not ledger.pid_alive(pid), timeout=5.0), "自动上锁后守护进程应退出")
        self.assertFalse(state_file.exists(), "自动上锁后状态文件应清理")
        self.assert_no_external_trace(rid, directory.name, self.REVIEW_NAME)

    def test_note_write_delays_auto_lock(self):
        self.env["AE_VAULT_IDLE_TIMEOUT_SECONDS"] = "1.8"
        self.env["AE_VAULT_POLL_INTERVAL_SECONDS"] = "0.05"
        self.create_vault(self.PASSWORD)
        self.unlock_cli()

        state_file = self.home / ".vault-daemon.json"
        pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
        directory, rid = self.build_private_review("synthetic-active-notes")
        proc, port = self.start_server(rid)

        # 持续写批注，总时长超过单次闲置时长 1.8s，应推迟自动上锁
        for idx in range(4):
            time.sleep(0.6)
            status, body = self.request(port, "POST", "/api/notes", {"page": 1, "text": f"Synthetic note {idx}"}, rid)
            self.assertEqual(status, 201, body)
            self.assertFalse(self._is_locked(), f"持续写入批注第 {idx} 次期间不应上锁")
            self.assertTrue(ledger.pid_alive(pid))

        # 停止写入后，经闲置时长应自动上锁
        self.assertTrue(_wait_until(self._is_locked, timeout=6.0), "停止写入批注并超过闲置时长后应自动上锁")
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertTrue(_wait_until(lambda: not ledger.pid_alive(pid), timeout=5.0))
        self.assertFalse(state_file.exists())

    def test_claimed_batch_delays_auto_lock_until_done(self):
        self.env["AE_VAULT_IDLE_TIMEOUT_SECONDS"] = "1.8"
        self.env["AE_VAULT_POLL_INTERVAL_SECONDS"] = "0.05"
        self.create_vault(self.PASSWORD)
        self.unlock_cli()

        state_file = self.home / ".vault-daemon.json"
        pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
        directory, rid = self.build_private_review("synthetic-claimed-batch")
        proc, port = self.start_server(rid)

        status, created = self.request(port, "POST", "/api/notes", {"page": 1, "text": "Synthetic busy note"}, rid)
        self.assertEqual(status, 201, created)
        status, submitted = self.request(port, "POST", "/api/handoff", {"message": "Synthetic work"}, rid)
        self.assertEqual(status, 200, submitted)
        claimed = self.cli("notes.py", "claim", rid)
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)
        self.assertTrue(json.loads(claimed.stdout)["claimed"])

        # 超过闲置时长 1.8s（等待 2.2s）期间，由于接收会话正在处理批次，应始终推迟上锁
        time.sleep(2.2)
        self.assertFalse(self._is_locked(), "接收会话处理批次期间不应自动上锁")
        self.assertIsNone(proc.poll(), "推迟上锁期间不应停止审阅服务")
        self.assertTrue(ledger.pid_alive(pid))

        # 解决并完成批次后，不再忙碌，经过闲置时长自动上锁
        resolved = self.cli("notes.py", "resolve", rid, created["note"]["id"], "--note", "Done")
        self.assertEqual(resolved.returncode, 0, resolved.stdout + resolved.stderr)
        done = self.cli("notes.py", "done", rid, "--seq", "1", "--summary", "Completed")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        self.assertTrue(_wait_until(self._is_locked, timeout=6.0), "批次完成后超过闲置时长应自动上锁")
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertTrue(_wait_until(lambda: not ledger.pid_alive(pid), timeout=5.0))

    def test_claimed_analysis_round_counts_as_busy(self):
        from unittest.mock import patch
        import analysis_store

        self.create_vault(self.PASSWORD)
        with patch.dict(os.environ, self.env, clear=False):
            self.unlock_cli()
            directory, _rid = self.build_private_review("synthetic-analysis-busy")
            analysis_store.start_question(directory, "Synthetic focus", page=1)
            claimed = analysis_store.claim(directory)
            self.assertIsNotNone(claimed)

            _latest, busy = vault_daemon.private_reviews_activity(self.mount, self.home)
            self.assertTrue(busy, "有已认领的分析轮次时应判定为忙碌并推迟上锁")

    def test_failed_lock_busy_volume_keeps_daemon_running_without_force_detach(self):
        self.env["AE_VAULT_IDLE_TIMEOUT_SECONDS"] = "0.4"
        self.env["AE_VAULT_POLL_INTERVAL_SECONDS"] = "0.05"
        self.env["AE_VAULT_FAKE_BUSY"] = "1"
        self.create_vault(self.PASSWORD)
        self.unlock_cli()

        state_file = self.home / ".vault-daemon.json"
        pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
        # 超过闲置时长多个周期后，卷占用导致未能上锁：卷保持解锁、守护进程保持运行、不强制卸载
        time.sleep(1.0)
        self.assertFalse(self._is_locked(), "卷被占用时绝不能强制卸载")
        self.assertTrue(self.mount.is_dir())
        self.assertTrue(ledger.pid_alive(pid), "未能上锁时守护进程应保持运行继续重试")
        self.assertTrue(state_file.is_file())

    def test_failed_lock_retries_and_succeeds_once_blocker_clears(self):
        self.env["AE_VAULT_IDLE_TIMEOUT_SECONDS"] = "0.4"
        self.env["AE_VAULT_POLL_INTERVAL_SECONDS"] = "0.05"
        self.create_vault(self.PASSWORD)
        self.unlock_cli()

        state_file = self.home / ".vault-daemon.json"
        pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
        directory, _rid = self.build_private_review("synthetic-retry-lock")
        manifest_path = directory / "review.json"
        original_manifest = manifest_path.read_bytes()
        # 暂时制造 review identity mismatch，使 vault_reviews.lock 抛出 reviews-not-stopped（未能上锁）
        broken = json.loads(original_manifest)
        broken["reviewId"] = "0000000000000000"
        manifest_path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")

        time.sleep(0.9)
        self.assertFalse(self._is_locked(), "存在未完全停止原因时应保持解锁")
        self.assertTrue(ledger.pid_alive(pid), "未能上锁时守护进程应保持运行")

        # 解除障碍后，守护进程在下一周期重试并成功自动上锁
        manifest_path.write_bytes(original_manifest)
        self.assertTrue(_wait_until(self._is_locked, timeout=6.0), "障碍解除后守护进程应重试并成功上锁")
        self.assertTrue(_wait_until(lambda: not ledger.pid_alive(pid), timeout=5.0))
        self.assertFalse(state_file.exists())


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试需要 POSIX")
class VaultDoctorTests(_VaultDaemonBase):
    def _doctor_json(self, *extra):
        proc = self.run_ae("doctor", "--json", *extra)
        doc = json.loads(proc.stdout)
        by_code = {item["code"]: item for item in doc["results"]}
        return proc, doc, by_code

    def test_doctor_vault_absent_is_clean_pass_without_creating_home(self):
        _proc, _doc, by_code = self._doctor_json()
        self.assertIn("vault", by_code)
        item = by_code["vault"]
        self.assertEqual(item["category"], "运行状态")
        self.assertEqual(item["category_id"], "runtime")
        self.assertEqual(item["level"], "通过")
        self.assertEqual(item["status"], "pass")
        self.assertEqual(item["fix_command"], "")
        self.assertFalse(self.home.exists())

        _proc_en, _doc_en, by_code_en = self._doctor_json("--locale", "en")
        self.assertEqual(by_code_en["vault"]["status"], "pass")
        self.assertIn("No vault", by_code_en["vault"]["message"])

    def test_doctor_reports_unsupported_platform_in_text_and_json(self):
        import contextlib
        import io
        from unittest.mock import patch

        ctx = ae.DoctorContext(
            skill_copy=self.root / "copy",
            repo=ROOT,
            record=None,
            ledger_home=self.home,
        )
        with patch.object(vault, "supported", return_value=False):
            ae.set_locale("zh-CN")
            self.addCleanup(ae.set_locale, "zh-CN")
            res_zh = ae.check_vault(ctx)
            self.assertEqual(res_zh.code, "vault")
            self.assertEqual(res_zh.category, ae.CATEGORY_RUNTIME)
            self.assertEqual(res_zh.level, ae.LEVEL_WARN)
            self.assertIn("不支持保险箱", res_zh.message)
            self.assertIn("macOS", res_zh.message)

            ae.set_locale("en")
            res_en = ae.check_vault(ctx)
            self.assertEqual(res_en.level, ae.LEVEL_WARN)
            self.assertIn("not supported", res_en.message)
            self.assertIn("macOS", res_en.message)

            # 通过完整 main 入口验证 --json 与文本输出
            out_json, err_json = io.StringIO(), io.StringIO()
            with (
                patch.dict(os.environ, {**self.env, "AE_VAULT_BACKEND": "hdiutil"}),
                contextlib.redirect_stdout(out_json),
                contextlib.redirect_stderr(err_json),
            ):
                ae.main(["doctor", "--json"])
            by_code = {item["code"]: item for item in json.loads(out_json.getvalue())["results"]}
            self.assertEqual(by_code["vault"]["status"], "warn")
            self.assertEqual(by_code["vault"]["level"], "警告")
            self.assertIn("不支持保险箱", by_code["vault"]["message"])

            out_text, err_text = io.StringIO(), io.StringIO()
            with (
                patch.dict(os.environ, {**self.env, "AE_VAULT_BACKEND": "hdiutil"}),
                contextlib.redirect_stdout(out_text),
                contextlib.redirect_stderr(err_text),
            ):
                ae.main(["--locale", "en", "doctor"])
            self.assertIn("vault:", out_text.getvalue())
            self.assertIn("not supported", out_text.getvalue())

    def test_doctor_reports_unlocked_vault_with_and_without_live_daemon(self):
        import signal

        self.create_vault(self.PASSWORD)
        # 已上锁状态：通过
        _proc, _doc, by_code = self._doctor_json()
        self.assertEqual(by_code["vault"]["status"], "pass")

        # 已解锁且守护进程运行中：通过
        self.unlock_cli()
        state_file = self.home / ".vault-daemon.json"
        pid = json.loads(state_file.read_text(encoding="utf-8"))["pid"]
        _proc, _doc, by_code = self._doctor_json()
        self.assertEqual(by_code["vault"]["status"], "pass")
        self.assertIn(str(pid), by_code["vault"]["message"])

        # 强杀守护进程（模拟守护进程异常退出、状态文件仍遗留）
        os.kill(pid, signal.SIGKILL)
        self.assertTrue(_wait_until(lambda: not vault_daemon.is_lock_held(self.home), timeout=5.0))
        self.assertTrue(state_file.is_file(), "SIGKILL 后模拟遗留状态文件场景")

        proc_fail, _doc_fail, by_code_fail = self._doctor_json()
        self.assertEqual(proc_fail.returncode, 1)
        item = by_code_fail["vault"]
        self.assertEqual(item["status"], "fail")
        self.assertEqual(item["level"], "失败")
        self.assertIn("守护进程", item["message"])
        self.assertIn("vault lock", item["fix_command"])

        # 文本输出（中英）都包含异常与修复命令
        text_zh = self.run_ae("doctor")
        self.assertEqual(text_zh.returncode, 1)
        self.assertIn("[失败] vault：", text_zh.stdout)
        self.assertIn("vault lock", text_zh.stdout)

        text_en = self.run_ae("--locale", "en", "doctor")
        self.assertEqual(text_en.returncode, 1)
        self.assertIn("no auto-lock daemon", text_en.stdout)
        self.assertIn("vault lock", text_en.stdout)

        # 状态文件也不存在时同样报缺失守护进程
        state_file.unlink()
        _p2, _d2, by_code2 = self._doctor_json()
        self.assertEqual(by_code2["vault"]["status"], "fail")
        self.assertIn("vault lock", by_code2["vault"]["fix_command"])

        # 执行修复命令（vault lock）后恢复健康
        fixed = self.run_ae("vault", "lock")
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        _p3, _d3, by_code3 = self._doctor_json()
        self.assertEqual(by_code3["vault"]["status"], "pass")

    def test_doctor_reports_leftover_mount_point_variants_with_safe_fix_commands(self):
        from unittest.mock import patch

        # 形态 A：无 sparsebundle，存在空的遗留挂载点
        self.mount.mkdir(parents=True, mode=0o700)
        proc_empty, _doc_empty, by_code_empty = self._doctor_json()
        self.assertEqual(proc_empty.returncode, 1)
        item = by_code_empty["vault"]
        self.assertEqual(item["status"], "fail")
        self.assertEqual(item["level"], "失败")
        self.assertIn("遗留挂载点", item["message"])
        self.assertIn("rmdir", item["fix_command"])
        self.assertIn(str(self.mount), item["fix_command"])

        text_en = self.run_ae("--locale", "en", "doctor")
        self.assertIn("leftover mount point", text_en.stdout)
        self.assertIn("rmdir", text_en.stdout)

        # 清理空挂载点后恢复 pass
        self.mount.rmdir()
        _p_ok, _d_ok, by_code_ok = self._doctor_json()
        self.assertEqual(by_code_ok["vault"]["status"], "pass")

        # 形态 B：卷存在且未挂载，但存在非空遗留挂载目录（绝不给 rm -rf，给检查命令）
        self.create_vault(self.PASSWORD)
        self.mount.mkdir(mode=0o700)
        (self.mount / "leftover.txt").write_text("leftover", encoding="utf-8")
        proc_nonempty, _doc_nonempty, by_code_nonempty = self._doctor_json()
        self.assertEqual(proc_nonempty.returncode, 1)
        item_b = by_code_nonempty["vault"]
        self.assertEqual(item_b["status"], "fail")
        self.assertNotIn("rm -rf", item_b["fix_command"])
        self.assertIn("ls -la", item_b["fix_command"])
        self.assertIn(str(self.mount), item_b["fix_command"])
        shutil.rmtree(self.mount)

        # 形态 C：模拟 macOS 卷未挂载但存在空 mount.noindex（Vault.status 返回 unlocked=False）
        self.mount.mkdir(mode=0o700)
        ctx = ae.DoctorContext(
            skill_copy=self.root / "copy",
            repo=ROOT,
            record=None,
            ledger_home=self.home,
        )
        with (
            patch.dict(os.environ, self.env, clear=False),
            patch.object(vault.Vault, "status", return_value=vault.VaultStatus(True, False)),
        ):
            ae.set_locale("zh-CN")
            res_c = ae.check_vault(ctx)
        self.assertEqual(res_c.level, ae.LEVEL_FAIL)
        self.assertIn("遗留挂载点", res_c.message)
        self.assertIn("rmdir", res_c.fix_command)
        self.mount.rmdir()

        # 形态 D：mount.noindex 为普通文件或符号链接（异常路径）
        self.mount.write_text("not a mount", encoding="utf-8")
        proc_file, _doc_file, by_code_file = self._doctor_json()
        self.assertEqual(proc_file.returncode, 1)
        self.assertEqual(by_code_file["vault"]["status"], "fail")
        self.assertIn("ls -la", by_code_file["vault"]["fix_command"])
        self.mount.unlink()

    def test_daemon_updates_state_file_when_config_changes_online(self):
        self.env["AE_VAULT_POLL_INTERVAL_SECONDS"] = "0.05"
        self.create_vault(self.PASSWORD)
        self.unlock_cli()

        state_file = self.home / ".vault-daemon.json"
        self.assertEqual(json.loads(state_file.read_text(encoding="utf-8"))["idleTimeoutSeconds"], 1800)

        changed = self.run_ae("vault", "config", "--idle-timeout", "10")
        self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
        self.assertTrue(
            _wait_until(
                lambda: (
                    state_file.is_file()
                    and json.loads(state_file.read_text(encoding="utf-8"))["idleTimeoutSeconds"] == 600
                ),
                timeout=3.0,
            ),
            "守护进程应在运行中感知新配置并更新状态文件里的闲置时长",
        )

    def test_uninstall_purge_accepts_vault_config_and_daemon_lock_after_destroy(self):
        self.create_vault(self.PASSWORD)
        self.assertEqual(self.run_ae("vault", "config", "--idle-timeout", "20").returncode, 0)
        self.unlock_cli()
        self.assertEqual(self.run_ae("vault", "lock").returncode, 0)
        code, output = self.terminal_ae("vault", "destroy", answers=[("DESTROY VAULT", "DESTROY VAULT")])
        self.assertEqual(code, 0, output)
        self.assertIsNone(ae.purge_guard(self.home))
        ae.purge_ledger(self.home)
        self.assertFalse(self.home.exists())


if __name__ == "__main__":
    unittest.main()
