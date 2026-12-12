"""通过 ae.py 子进程验证保险箱。所有卷都在合成测试目录中。"""

import errno
import json
import os
import plistlib
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


AE = Path(__file__).resolve().parents[1] / "ae.py"


class _VaultCLITestCase(unittest.TestCase):
    BACKEND = "fake"

    def setUp(self):
        parent = None
        if self.BACKEND == "hdiutil":
            # 完整单元组会把 HOME 重定向到 TMPDIR，Spotlight 无法核验其中挂载点的索引状态。
            # 仅显式启用的 macOS 真卷用例在登录用户目录下建临时根，子进程仍使用合成 HOME。
            import pwd

            parent = Path(pwd.getpwuid(os.getuid()).pw_dir)
        self.root = Path(tempfile.mkdtemp(prefix=".ae-vault-test-", dir=parent)).resolve()
        self.home = self.root / "ledger"
        self.mount = self.home / "mount.noindex"
        self.addCleanup(self.cleanup_vault)
        fake_home = self.root / "home"
        fake_home.mkdir()

        self.env = {
            **os.environ,
            "HOME": str(fake_home),
            "CLAUDE_SKILLS_DIR": str(fake_home / ".claude" / "skills"),
            "AE_HOME": str(self.home),
            "AE_LOCALE": "zh-CN",
            "AE_VAULT_BACKEND": self.BACKEND,
            "AE_VAULT_FAKE_BUSY": "0",
        }

    def cleanup_vault(self):
        if self.BACKEND == "hdiutil" and self.mount.is_mount():
            self.run_ae("vault", "lock")
            if self.mount.is_mount():
                subprocess.run(
                    ["/usr/bin/hdiutil", "detach", str(self.mount)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=30,
                )
            self.assertFalse(self.mount.is_mount(), f"合成保险箱仍挂载在 {self.mount}")
        elif (self.home / ".vault-daemon.json").exists():
            # 清理后台守护进程，避免解锁态结束的测试遗留孤儿进程
            self.env["AE_VAULT_FAKE_BUSY"] = "0"
            self.run_ae("vault", "lock")
        shutil.rmtree(self.root)

    def run_ae(self, *args, input_text=""):
        return subprocess.run(
            [sys.executable, str(AE), *args],
            input=input_text,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            start_new_session=True,
            timeout=30,
        )

    def terminal_ae(self, *args, answers=()):
        import pty

        argv = [sys.executable, str(AE), *args]
        pid, terminal = pty.fork()
        if pid == 0:
            os.execve(argv[0], argv, self.env)
        output = bytearray()
        offset = 0
        remaining = list(answers)
        deadline = time.monotonic() + 45
        exited = False
        try:
            while time.monotonic() < deadline:
                if not select.select([terminal], [], [], max(0, deadline - time.monotonic()))[0]:
                    break
                try:
                    data = os.read(terminal, 4096)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    data = b""
                if not data:
                    _, status = os.waitpid(pid, 0)
                    exited = True
                    decoded = output.decode("utf-8", errors="replace").replace("\r\n", "\n")
                    self.assertEqual(remaining, [], decoded)
                    return os.waitstatus_to_exitcode(status), decoded
                output.extend(data)
                if remaining:
                    prompt, answer = remaining[0]
                    needle = prompt.encode("utf-8")
                    found = output.find(needle, offset)
                    if found != -1:
                        os.write(terminal, answer.encode("utf-8") + b"\n")
                        offset = found + len(needle)
                        remaining.pop(0)
            self.fail(f"保险箱终端命令超时：{args}")
        finally:
            os.close(terminal)
            if not exited:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def create_vault(self, password):
        result, output = self.terminal_ae(
            "vault", "create", answers=[("yes", "yes"), ("设置口令", password), ("再次输入口令", password)]
        )
        self.assertEqual(result, 0, output)

    def assert_status(self, *, exists, unlocked):
        status = self.run_ae("vault", "status", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        payload = json.loads(status.stdout)
        self.assertEqual(
            {"exists": payload["exists"], "unlocked": payload["unlocked"]}, {"exists": exists, "unlocked": unlocked}
        )
        self.assertIn("idleTimeoutMinutes", payload)
        self.assertIn("idleTimeoutSeconds", payload)
        self.assertIn("daemon", payload)


@unittest.skipUnless(os.name == "posix", "假保险箱用例需要 POSIX")
class VaultCLI(_VaultCLITestCase):
    def test_status_without_a_vault_does_not_create_storage(self):
        result = self.run_ae("vault", "status", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["exists"], False)
        self.assertEqual(payload["unlocked"], False)
        self.assertEqual(payload["idleTimeoutMinutes"], 30)
        self.assertEqual(payload["idleTimeoutSeconds"], 1800)
        self.assertEqual(payload["daemon"], {"running": False, "pid": None, "unlockedAt": None})
        self.assertFalse(self.home.exists())

    def assert_notice_document(self, output, name):
        """告知里的完整说明链接与输出语言一致，指向仓库里存在的文档。"""
        self.assertIn(f"/docs/{name}\n", output.replace("\r\n", "\n"))
        self.assertTrue((AE.parent / "docs" / name).is_file())

    def test_create_requires_disclosure_confirmation_and_matching_passwords(self):
        password = "synthetic-create-secret"
        result, output = self.terminal_ae("vault", "create", answers=[("yes", "no")])
        self.assertNotEqual(result, 0, output)
        for notice in ("模型服务商", "会话记录", "外部程序", "无法恢复", "彻底擦除"):
            self.assertIn(notice, output)
        self.assert_notice_document(output, "vault-privacy.zh-CN.md")
        self.assertFalse(self.home.exists())
        result, output = self.terminal_ae("--locale", "en", "vault", "create", answers=[("yes", "no")])
        self.assertNotEqual(result, 0, output)
        self.assert_notice_document(output, "vault-privacy.en.md")

        result, output = self.terminal_ae(
            "vault", "create", answers=[("yes", "yes"), ("设置口令", password), ("再次输入口令", "mismatch")]
        )
        self.assertNotEqual(result, 0, output)
        self.assertIn("两次输入的口令不一致", output)
        self.assertNotIn(password, output)
        self.assertFalse(self.home.exists())

        result, output = self.terminal_ae(
            "vault", "create", answers=[("yes", "yes"), ("设置口令", password), ("再次输入口令", password)]
        )
        self.assertEqual(result, 0, output)
        self.assertIn("已创建", output)
        self.assertNotIn(password, output)
        status = self.run_ae("vault", "status", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        payload = json.loads(status.stdout)
        self.assertEqual(
            {"exists": payload["exists"], "unlocked": payload["unlocked"]}, {"exists": True, "unlocked": False}
        )

        duplicate = self.run_ae("vault", "create")
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("保险箱已存在", duplicate.stderr)

    def test_unlock_requires_a_terminal_and_lock_preserves_an_occupied_mount(self):
        password = "synthetic-unlock-secret"
        self.create_vault(password)

        piped = self.run_ae("vault", "unlock", input_text=password + "\n")
        self.assertNotEqual(piped.returncode, 0)
        self.assertEqual(piped.stderr.strip(), "需要可交互的终端。")
        self.assertEqual(piped.stdout, "")

        result, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", "synthetic-wrong-password")])
        self.assertNotEqual(result, 0, output)
        self.assertEqual(output.splitlines()[-1], "口令不正确")
        self.assertNotIn("synthetic-wrong-password", output)
        self.assert_status(exists=True, unlocked=False)

        result, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", password)])
        self.assertEqual(result, 0, output)
        self.assertNotIn(password, output)
        self.assert_status(exists=True, unlocked=True)
        self.env["AE_VAULT_FAKE_BUSY"] = "1"
        lock = self.run_ae("vault", "lock")
        self.assertNotEqual(lock.returncode, 0)
        self.assertIn("未能上锁", lock.stderr)
        self.assert_status(exists=True, unlocked=True)

        self.env["AE_VAULT_FAKE_BUSY"] = "0"
        result = self.run_ae("vault", "lock")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_status(exists=True, unlocked=False)

    def test_passwd_rejects_the_old_password_after_change(self):
        password, replacement = "synthetic-before-change", "合成新口令"
        self.create_vault(password)

        result, output = self.terminal_ae(
            "vault",
            "passwd",
            answers=[("当前口令", password), ("设置口令", replacement), ("再次输入口令", replacement)],
        )
        self.assertEqual(result, 0, output)
        self.assertNotIn(password, output)
        self.assertNotIn(replacement, output)

        result, output = self.terminal_ae("vault", "unlock", "--locale", "en", answers=[("Enter password:", password)])
        self.assertNotEqual(result, 0, output)
        self.assertEqual(output.splitlines()[-1], "Incorrect password")
        self.assert_status(exists=True, unlocked=False)

        result, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", replacement)])
        self.assertEqual(result, 0, output)
        self.assertNotIn(replacement, output)
        self.assert_status(exists=True, unlocked=True)
        busy = self.run_ae("vault", "passwd")
        self.assertNotEqual(busy.returncode, 0)
        self.assertIn("ae.py vault lock", busy.stderr)

    def test_destroy_requires_the_exact_confirmation_phrase(self):
        self.create_vault("synthetic-destroy-secret")
        result, output = self.terminal_ae("vault", "destroy", answers=[("DESTROY VAULT", "yes")])
        self.assertNotEqual(result, 0, output)
        self.assert_status(exists=True, unlocked=False)

        result, output = self.terminal_ae("vault", "destroy", answers=[("DESTROY VAULT", "DESTROY VAULT")])
        self.assertEqual(result, 0, output)
        self.assert_status(exists=False, unlocked=False)

    @unittest.skipUnless(sys.platform == "linux", "检查 Linux 默认后端")
    def test_linux_production_vault_commands_are_unsupported(self):
        self.env.pop("AE_VAULT_BACKEND")
        moves = (("move-in", "synthetic"), ("move-out", "synthetic", "--to", str(self.root / "out")))
        plain = (("create",), ("unlock",), ("lock",), ("status",), ("config",), ("passwd",), ("destroy",))
        for action in plain + moves:
            with self.subTest(action=action):
                result = self.run_ae("vault", *action)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("当前平台不支持保险箱", result.stderr)
        self.assertFalse(self.home.exists())


@unittest.skipUnless(
    sys.platform == "darwin"
    and os.environ.get("AE_TEST_REAL_VAULT") == "1"
    and not (os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")),
    "真实加密卷仅用于本机 macOS 验证（AE_TEST_REAL_VAULT=1），CI 跳过",
)
class MacVaultCLI(_VaultCLITestCase):
    BACKEND = "hdiutil"

    def test_real_volume_lifecycle(self):
        original, replacement = "synthetic-mac-volume-secret", "合成卷新口令"
        self.create_vault(original)
        self.assert_status(exists=True, unlocked=False)
        image = self.home / "vault.sparsebundle"
        details = subprocess.run(
            ["/usr/bin/hdiutil", "isencrypted", str(image), "-plist"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(details.returncode, 0)
        self.assertTrue(plistlib.loads(details.stdout)["encrypted"])

        result, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", "synthetic-wrong-secret")])
        self.assertNotEqual(result, 0, output)
        self.assertEqual(output.splitlines()[-1], "口令不正确")

        result, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", original)])
        self.assertEqual(result, 0, output)
        self.assertNotIn(original, output)
        self.assert_status(exists=True, unlocked=True)
        self.assertTrue(self.mount.is_mount())
        table = subprocess.run(["/sbin/mount"], capture_output=True, check=True, timeout=10).stdout
        expected_path = os.fsencode(f" on {self.mount} (")
        self.assertTrue(any(expected_path in line and b"nobrowse" in line for line in table.splitlines()))
        self.assert_indexing_disabled()

        payload = self.mount / "synthetic.txt"
        payload.write_text("合成保险箱材料", encoding="utf-8")
        with subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"], cwd=self.mount, stdin=subprocess.PIPE
        ) as holder:
            try:
                busy = self.run_ae("vault", "lock")
                self.assertNotEqual(busy.returncode, 0)
                self.assertIn("未能上锁", busy.stderr)
                self.assert_status(exists=True, unlocked=True)
            finally:
                holder.communicate(input=b"", timeout=10)
        self.lock_vault()

        result, output = self.terminal_ae(
            "vault",
            "passwd",
            answers=[("当前口令", original), ("设置口令", replacement), ("再次输入口令", replacement)],
        )
        self.assertEqual(result, 0, output)
        self.assertNotIn(replacement, output)
        result, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", original)])
        self.assertNotEqual(result, 0, output)
        self.assertEqual(output.splitlines()[-1], "口令不正确")
        result, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", replacement)])
        self.assertEqual(result, 0, output)
        self.assertEqual(payload.read_text(encoding="utf-8"), "合成保险箱材料")
        self.assert_indexing_disabled()
        self.lock_vault()
        self.assertFalse(payload.exists())

        result, output = self.terminal_ae("vault", "destroy", answers=[("DESTROY VAULT", "DESTROY VAULT")])
        self.assertEqual(result, 0, output)
        self.assert_status(exists=False, unlocked=False)

    def lock_vault(self):
        lock = self.run_ae("vault", "lock")
        self.assertEqual(lock.returncode, 0, lock.stderr)
        self.assertFalse(self.mount.is_mount())
        self.assert_status(exists=True, unlocked=False)

    def assert_indexing_disabled(self):
        index = subprocess.run(
            ["/usr/bin/mdutil", "-s", str(self.mount)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env={**os.environ, "LC_ALL": "C"},
            timeout=15,
        )
        self.assertEqual(index.returncode, 0)
        self.assertRegex(index.stdout, rb"Indexing( and searching)? disabled")
