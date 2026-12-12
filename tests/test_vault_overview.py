"""通过 HTTP 与 CLI 验证审阅总览中的保险箱状态、解锁、上锁、混排与零留痕边界（#236）。"""

from __future__ import annotations

import atexit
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
from unittest import mock

import host_isolation
from tests.test_vault_cli import AE, _VaultCLITestCase

host_isolation.require_for_module(__name__)

SCRIPTS = AE.parent / "skill" / "annotation-everything" / "scripts"

_IMPORT_HOME = tempfile.mkdtemp(prefix="ae-vault-overview-import-")
atexit.register(shutil.rmtree, _IMPORT_HOME, True)
os.environ["AE_HOME"] = _IMPORT_HOME
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import review_overview  # noqa: E402
import vault  # noqa: E402


class _VaultServiceTestCase(_VaultCLITestCase):
    """启动真实 serve.py 与总览首页的公共步骤。test_vault_move 也继承它。"""

    PASSWORD = "synthetic-overview-vault-secret-99"

    def unlock(self, password=None):
        code, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", password or self.PASSWORD)])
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
        return self.wait_for_server(process)

    def wait_for_server(self, process):
        self.addCleanup(self.stop_server, process)
        output = bytearray()
        port = None
        deadline = time.monotonic() + 8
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
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "Content-Type": "application/json",
        }
        if rid:
            headers["X-AE-Review"] = rid
        if host_id:
            headers["X-AE-Host"] = host_id
        status, _, raw = self.raw_request(port, method, path, body=body, headers=headers)
        return status, json.loads(raw)

    def raw_request(self, port, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            payload = (
                body if isinstance(body, (bytes, bytearray, str)) else (json.dumps(body) if body is not None else None)
            )
            connection.request(method, path, payload, headers or {})
            response = connection.getresponse()
            resp_headers = {k.lower(): v for k, v in response.getheaders()}
            raw = response.read()
            return response.status, resp_headers, raw
        finally:
            connection.close()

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

    def start_overview_home(self, *extra):
        proc, port = self.start_server("overview", "--debug", *extra)
        status, health = self.request(port, "GET", "/api/health")
        self.assertEqual(status, 200, health)
        return proc, port, health["hostId"]


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试使用 POSIX 终端")
class VaultOverviewTests(_VaultServiceTestCase):
    PRIVATE_NAME = "Synthetic Private Quarterly Brief"
    ORDINARY_NAME = "Synthetic Ordinary Draft"

    def setUp(self):
        super().setUp()
        self.env["AE_VAULT_UNLOCK_BACKOFF_BASE"] = "0.08"

    def make_private_and_ordinary(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_report()
        repo = self.root / "git-repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        ordinary_dir = repo / "ordinary-review"
        private_dir = self.mount / "private-review"
        built_ordinary = self.build(source, ordinary_dir, "--name", self.ORDINARY_NAME)
        self.assertEqual(built_ordinary.returncode, 0, built_ordinary.stdout + built_ordinary.stderr)
        built_private = self.build(source, private_dir, "--name", self.PRIVATE_NAME)
        self.assertEqual(built_private.returncode, 0, built_private.stdout + built_private.stderr)
        ordinary_rid = json.loads((ordinary_dir / "review.json").read_bytes())["reviewId"]
        private_rid = json.loads((private_dir / "review.json").read_bytes())["reviewId"]
        return repo, ordinary_dir, ordinary_rid, private_dir, private_rid

    def test_overview_home_refuses_private_scope_and_hook_working_directory(self):
        _, _, _, private_dir, private_rid = self.make_private_and_ordinary()
        for cwd, options in (
            (self.root, ["--under", str(private_dir)]),
            (private_dir, ["--on-handoff", "python3"]),
            (self.root, ["--on-handoff", f'python3 "{private_dir}/hook.py"']),
            (self.root, ["--on-handoff", f'python3 script.py --file="{private_dir}/file"']),
        ):
            with self.subTest(option=options[0]):
                result = subprocess.run(
                    [sys.executable, str(SCRIPTS / "serve.py"), "overview", "--no-open", *options],
                    cwd=cwd,
                    env=self.env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unsafe-path", result.stderr)
                self.assertNotIn(str(private_dir), result.stdout + result.stderr)
                self.assertFalse((self.home / ".overview-home-status.json").exists())
                self.assert_no_external_trace(private_rid, private_dir.name, self.PRIVATE_NAME)

    def test_overview_vault_states_and_mixed_rows_without_leak(self):
        # 1) 未创建保险箱：状态明确为 absent，不创建卷文件
        _, home_port, _host_id = self.start_overview_home()
        status, data = self.request(home_port, "GET", "/api/overview")
        self.assertEqual(status, 200, data)
        self.assertEqual(
            data["vault"],
            {"supported": True, "exists": False, "unlocked": False, "state": "absent"},
        )
        self.assertEqual(data["reviews"], [])
        self.assertFalse((self.home / "vault.sparsebundle").exists())

        # 2) 创建保险箱、建立普通与隐私审阅后上锁：上锁时只返回一个状态项且无数量/名称/路径/标识/活动
        repo, _ordinary_dir, ordinary_rid, private_dir, private_rid = self.make_private_and_ordinary()
        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)

        status, headers, raw = self.raw_request(
            home_port, "GET", "/api/overview", headers={"Host": f"127.0.0.1:{home_port}"}
        )
        self.assertEqual(status, 200, raw)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(headers.get("cache-control"), "no-store")
        data = json.loads(raw)
        self.assertEqual(
            data["vault"],
            {"supported": True, "exists": True, "unlocked": False, "state": "locked"},
        )
        self.assertEqual(set(data["vault"].keys()), {"supported", "exists", "unlocked", "state"})
        self.assertEqual([row["reviewId"] for row in data["reviews"]], [ordinary_rid])
        for secret in (private_rid, self.PRIVATE_NAME, private_dir.name, str(private_dir)):
            self.assertNotIn(secret, raw.decode("utf-8"))

        # 3) 解锁后：隐私审阅与普通审阅混排，隐私审阅带 private=True 且工作区统一为 vault，不关联外部 git 仓库
        self.unlock()
        self.addCleanup(self.run_ae, "vault", "lock")
        status, data = self.request(home_port, "GET", "/api/overview")
        self.assertEqual(status, 200, data)
        self.assertEqual(
            data["vault"],
            {"supported": True, "exists": True, "unlocked": True, "state": "unlocked"},
        )
        by_id = {row["reviewId"]: row for row in data["reviews"]}
        self.assertEqual(set(by_id.keys()), {ordinary_rid, private_rid})

        priv = by_id[private_rid]
        self.assertTrue(priv["private"])
        self.assertEqual(priv["workspace"], "vault")
        self.assertEqual(priv["workspaceKind"], "vault")
        self.assertEqual(priv["path"], "private-review")
        self.assertEqual(priv["name"], self.PRIVATE_NAME)
        self.assertNotEqual(priv["workspace"], repo.name)

        ord_row = by_id[ordinary_rid]
        self.assertFalse(ord_row["private"])
        self.assertEqual(ord_row["workspace"], repo.name)
        self.assertEqual(ord_row["workspaceKind"], "directory")

    def test_private_review_workspace_never_associates_with_outer_git_repo(self):
        # 即使 AE_HOME 处于一个 git 仓库内部，隐私审阅的工作区也必须是保险箱而非该 git 仓库
        outer_git = self.root / "outer-git"
        outer_git.mkdir()
        subprocess.run(["git", "init", "-q", str(outer_git)], check=True, capture_output=True)
        old_home = self.home
        self.home = outer_git / "ledger"
        self.mount = self.home / "mount.noindex"
        self.env["AE_HOME"] = str(self.home)
        self.addCleanup(setattr, self, "home", old_home)

        self.create_vault(self.PASSWORD)
        self.unlock()
        self.addCleanup(self.run_ae, "vault", "lock")
        source = self.make_report()
        private_dir = self.mount / "nested-private"
        built = self.build(source, private_dir, "--name", self.PRIVATE_NAME)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        private_rid = json.loads((private_dir / "review.json").read_bytes())["reviewId"]

        _, home_port, _ = self.start_overview_home()
        status, data = self.request(home_port, "GET", "/api/overview")
        self.assertEqual(status, 200, data)
        priv = next(row for row in data["reviews"] if row["reviewId"] == private_rid)
        self.assertTrue(priv["private"])
        self.assertEqual(priv["workspace"], "vault")
        self.assertEqual(priv["workspaceKind"], "vault")
        self.assertNotEqual(priv["workspace"], outer_git.name)

    def test_unsupported_platform_reports_explicit_vault_state(self):
        old_env = os.environ.get("AE_HOME")
        os.environ["AE_HOME"] = str(self.home)
        self.addCleanup(os.environ.__setitem__, "AE_HOME", old_env)
        with mock.patch.object(vault, "supported", return_value=False):
            info = review_overview.vault_status()
        self.assertEqual(
            info,
            {"supported": False, "exists": False, "unlocked": False, "state": "unsupported"},
        )

    def test_vault_status_and_unlock_security_guards_and_backoff(self):
        self.create_vault(self.PASSWORD)
        _, home_port, host_id = self.start_overview_home()
        good_host = {"Host": f"127.0.0.1:{home_port}"}
        same_home = {
            **good_host,
            "Origin": f"http://127.0.0.1:{home_port}",
            "Content-Type": "application/json",
            "X-AE-Host": host_id,
        }

        # GET /api/vault/status 正常工作且不泄露数量、无 CORS、no-store
        status, headers, raw = self.raw_request(home_port, "GET", "/api/vault/status", headers=good_host)
        self.assertEqual(status, 200, raw)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(headers.get("cache-control"), "no-store")
        body = json.loads(raw)
        self.assertEqual(body["vault"], {"supported": True, "exists": True, "unlocked": False, "state": "locked"})

        # POST /api/vault/unlock 安全门：Host / Origin / 缺 Origin / Sec-Fetch-Site / Content-Type / X-AE-Host / 无 CORS
        guard_cases = [
            ({**same_home, "Host": f"evil.example:{home_port}"}, 421, "bad-host"),
            ({**same_home, "Origin": "http://evil.example"}, 403, "bad-origin"),
            ({k: v for k, v in same_home.items() if k != "Origin"}, 403, "no-origin"),
            ({**same_home, "Sec-Fetch-Site": "cross-site"}, 403, "cross-site"),
            ({**same_home, "Content-Type": "text/plain"}, 415, "bad-content-type"),
            ({**same_home, "X-AE-Host": "wrong-host-id"}, 409, "host-mismatch"),
            ({k: v for k, v in same_home.items() if k != "X-AE-Host"}, 409, "host-mismatch"),
        ]
        for hdrs, expected_status, expected_code in guard_cases:
            with self.subTest(expected_code=expected_code):
                s, h, r = self.raw_request(home_port, "POST", "/api/vault/unlock", {"password": self.PASSWORD}, hdrs)
                self.assertEqual(s, expected_status, r)
                self.assertNotIn("access-control-allow-origin", h)
                self.assertEqual(json.loads(r)["code"], expected_code)
                self.assertNotIn(self.PASSWORD.encode(), r)

        # 拒绝 URL 查询参数带口令、未知字段与空口令
        query_secret = "query-secret-must-not-log"
        s, _, r = self.raw_request(
            home_port, "POST", f"/api/vault/unlock?password={query_secret}", {"password": self.PASSWORD}, same_home
        )
        self.assertEqual(s, 400, r)
        self.assertNotIn(query_secret.encode(), r)
        self.assertNotIn(self.PASSWORD.encode(), r)

        for bad_body in ({"password": ""}, {"password": self.PASSWORD, "extra": 1}, ["not-dict"]):
            s, _, r = self.raw_request(home_port, "POST", "/api/vault/unlock", bad_body, same_home)
            self.assertEqual(s, 400, r)
            self.assertNotIn(self.PASSWORD.encode(), r)

        # 连续口令错误：只提示「口令不正确」，不回显口令，且退避等待时间逐次递增
        wrong_secret = "wrong-passphrase-never-echo-123"
        delays = []
        for attempt in range(3):
            s, h, r = self.raw_request(home_port, "POST", "/api/vault/unlock", {"password": wrong_secret}, same_home)
            self.assertEqual(s, 403, r)
            self.assertNotIn("access-control-allow-origin", h)
            self.assertNotIn(wrong_secret.encode(), r)
            payload = json.loads(r)
            self.assertEqual(payload["code"], "wrong-password")
            self.assertEqual(payload["error"], "口令不正确")
            delay = payload["retryAfter"]
            self.assertGreater(delay, 0)
            delays.append(delay)

            # 冷却期内再次请求被 429 拦截（即使口令正确）
            s_limited, h_limited, r_limited = self.raw_request(
                home_port, "POST", "/api/vault/unlock", {"password": self.PASSWORD}, same_home
            )
            self.assertEqual(s_limited, 429, r_limited)
            self.assertNotIn("access-control-allow-origin", h_limited)
            self.assertEqual(json.loads(r_limited)["code"], "unlock-rate-limited")
            self.assertNotIn(self.PASSWORD.encode(), r_limited)
            time.sleep(delay + 0.03)

        self.assertLess(delays[0], delays[1])
        self.assertLess(delays[1], delays[2])

        # 冷却结束后传入正确口令解锁成功
        s, h, r = self.raw_request(home_port, "POST", "/api/vault/unlock", {"password": self.PASSWORD}, same_home)
        self.addCleanup(self.run_ae, "vault", "lock")
        self.assertEqual(s, 200, r)
        self.assertNotIn("access-control-allow-origin", h)
        self.assertNotIn(self.PASSWORD.encode(), r)
        self.assertEqual(json.loads(r)["vault"]["state"], "unlocked")
        self.assert_status(exists=True, unlocked=True)

        # 首页日志与卷外所有文件绝不含正确口令、错误口令或查询串口令
        self.assert_no_external_trace(self.PASSWORD, wrong_secret, query_secret)

    def test_vault_lock_via_overview_home_stops_reviews_and_reports_per_review_failures(self):
        _repo, ordinary_dir, ordinary_rid, private_dir, private_rid = self.make_private_and_ordinary()
        self.addCleanup(self.run_ae, "vault", "lock")
        _, home_port, host_id = self.start_overview_home()
        same_home = {
            "Host": f"127.0.0.1:{home_port}",
            "Origin": f"http://127.0.0.1:{home_port}",
            "Content-Type": "application/json",
            "X-AE-Host": host_id,
        }

        # 上锁接口同样执行安全门
        for bad_headers, expected in (
            ({**same_home, "Host": f"evil.example:{home_port}"}, 421),
            ({**same_home, "Origin": "http://evil.example"}, 403),
            ({**same_home, "Content-Type": "text/plain"}, 415),
            ({**same_home, "X-AE-Host": "other"}, 409),
        ):
            s, h, _ = self.raw_request(home_port, "POST", "/api/vault/lock", {}, bad_headers)
            self.assertEqual(s, expected)
            self.assertNotIn("access-control-allow-origin", h)

        # 审阅宿主不暴露 /api/vault/* 写操作
        _, ordinary_port = self.start_server(ordinary_dir)
        review_same = {
            "Host": f"127.0.0.1:{ordinary_port}",
            "Origin": f"http://127.0.0.1:{ordinary_port}",
            "Content-Type": "application/json",
            "X-AE-Review": ordinary_rid,
        }
        s, _, _ = self.raw_request(
            ordinary_port, "GET", "/api/vault/status", headers={"Host": f"127.0.0.1:{ordinary_port}"}
        )
        self.assertEqual(s, 404)
        for endpoint in ("/api/vault/unlock", "/api/vault/lock"):
            s, _, _ = self.raw_request(ordinary_port, "POST", endpoint, {}, review_same)
            self.assertEqual(s, 405)

        # 制造一份「未完全停止」的隐私审阅（已认领批次未完成）：首页上锁必须报「未能上锁」并逐份给出原因，卷保持解锁
        bound = self.cli(
            "wakeup.py", "bind", private_rid, "--adapter", "wait", "--harness", "synthetic", "--session", "s1"
        )
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        priv_proc, priv_port = self.start_server(private_rid)
        _, priv_health = self.request(priv_port, "GET", "/api/health")
        binding_id = priv_health["receiver"]["bindingId"]
        s, _ = self.request(priv_port, "POST", "/api/notes", {"page": 1, "text": "Hold batch"}, private_rid)
        self.assertEqual(s, 201)
        s, _ = self.request(
            priv_port, "POST", "/api/handoff", {"message": "Keep busy", "receiverBindingId": binding_id}, private_rid
        )
        self.assertEqual(s, 200)
        claimed = self.cli("notes.py", "claim", private_rid, "--harness", "synthetic", "--session", "s1")
        self.assertEqual(claimed.returncode, 0, claimed.stdout + claimed.stderr)

        s, h, raw = self.raw_request(home_port, "POST", "/api/vault/lock", {}, same_home)
        self.assertEqual(s, 409, raw)
        self.assertNotIn("access-control-allow-origin", h)
        lock_err = json.loads(raw)
        self.assertEqual(lock_err["code"], "reviews-not-stopped")
        self.assertIn("未能上锁", lock_err["error"])
        self.assertEqual(lock_err["vault"]["state"], "unlocked")
        self.assertEqual(len(lock_err["reviews"]), 1)
        self.assertEqual(lock_err["reviews"][0]["reviewId"], private_rid)
        self.assertEqual(lock_err["reviews"][0]["name"], self.PRIVATE_NAME)
        self.assertTrue(lock_err["reviews"][0]["reasons"])
        self.assert_status(exists=True, unlocked=True)
        # 即使上锁失败返回了审阅名，首页日志和卷外文件也绝不得出现隐私审阅信息
        self.assert_no_external_trace(private_rid, self.PRIVATE_NAME, private_dir.name, str(private_dir))

        # 交回批次后，再经首页上锁：自动停止运行中的隐私审阅并卸载卷
        done = self.cli(
            "notes.py",
            "done",
            private_rid,
            "--seq",
            "1",
            "--summary",
            "Done",
            "--harness",
            "synthetic",
            "--session",
            "s1",
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        s, h, raw = self.raw_request(home_port, "POST", "/api/vault/lock", {}, same_home)
        self.assertEqual(s, 200, raw)
        self.assertNotIn("access-control-allow-origin", h)
        self.assertEqual(json.loads(raw)["vault"]["state"], "locked")
        self.assertEqual(priv_proc.wait(timeout=8), 0)
        self.assert_status(exists=True, unlocked=False)

        # 上锁后总览恢复只返回状态项且无隐私审阅，卷外零留痕
        s, data = self.request(home_port, "GET", "/api/overview")
        self.assertEqual(s, 200, data)
        self.assertEqual(data["vault"]["state"], "locked")
        self.assertEqual([r["reviewId"] for r in data["reviews"]], [ordinary_rid])
        self.assert_no_external_trace(private_rid, self.PRIVATE_NAME, private_dir.name, str(private_dir))

    def test_unlocked_private_review_supports_archive_start_stop_and_scope_boundaries(self):
        _repo, ordinary_dir, ordinary_rid, private_dir, private_rid = self.make_private_and_ordinary()
        self.addCleanup(self.run_ae, "vault", "lock")
        _, home_port, host_id = self.start_overview_home()

        # 1) 总览首页：归档与取消归档隐私审阅、启动与停止隐私审阅
        s, archived = self.request(
            home_port, "POST", "/api/overview/archive", {"reviewId": private_rid, "archived": True}, host_id=host_id
        )
        self.assertEqual(s, 200, archived)
        self.assertEqual((archived["reviewId"], archived["archived"]), (private_rid, True))
        self.assertTrue((private_dir / ".annotation-archived").is_file())
        s, data = self.request(home_port, "GET", "/api/overview")
        self.assertEqual(s, 200, data)
        priv_row = next(r for r in data["reviews"] if r["reviewId"] == private_rid)
        self.assertTrue(priv_row["archived"])

        s, unarchived = self.request(
            home_port, "POST", "/api/overview/archive", {"reviewId": private_rid, "archived": False}, host_id=host_id
        )
        self.assertEqual(s, 200, unarchived)
        self.assertFalse((private_dir / ".annotation-archived").exists())

        s, started = self.request(home_port, "POST", "/api/overview/start", {"reviewId": private_rid}, host_id=host_id)
        self.assertEqual(s, 200, started)
        s, stopped = self.request(
            home_port, "POST", "/api/overview/stop", {"reviewId": private_rid, "scope": "all"}, host_id=host_id
        )
        self.assertEqual(s, 200, stopped)
        self.assertEqual(stopped["state"], "stopped")

        # 2) 对照页总览视图：普通审阅的 workspace 不含隐私审阅；隐私审阅的 workspace 固定为 vault 且不含普通审阅
        _, ordinary_port = self.start_server(ordinary_dir)
        _, priv_port = self.start_server(private_dir)

        s, ord_ws = self.request(ordinary_port, "GET", "/api/overview?scope=workspace")
        self.assertEqual(s, 200, ord_ws)
        self.assertEqual([r["reviewId"] for r in ord_ws["reviews"]], [ordinary_rid])
        self.assertEqual(ord_ws["vault"]["state"], "unlocked")

        s, legacy = self.request(ordinary_port, "GET", "/api/overview?scope=all")
        self.assertEqual(s, 200, legacy)
        self.assertEqual([r["reviewId"] for r in legacy["reviews"]], [ordinary_rid])
        self.assertNotIn(private_rid, json.dumps(legacy))
        s, _, raw = self.raw_request(
            ordinary_port, "GET", "/api/overview?scope=all", headers={"X-AE-Vault-Viewer": "1"}
        )
        ord_all = json.loads(raw)
        self.assertEqual(s, 200, ord_all)
        self.assertEqual({r["reviewId"] for r in ord_all["reviews"]}, {ordinary_rid, private_rid})

        # 普通审阅 workspace 范围拒绝停止隐私审阅
        s, out_of_scope = self.request(
            ordinary_port,
            "POST",
            "/api/overview/stop",
            {"reviewId": private_rid, "scope": "workspace"},
            rid=ordinary_rid,
        )
        self.assertEqual(s, 404, out_of_scope)
        self.assertEqual(out_of_scope["code"], "overview-review-out-of-scope")

        # 普通审阅对照页也能通过 /api/overview/archive 归档/取消归档隐私审阅
        s, rev_arch = self.request(
            ordinary_port,
            "POST",
            "/api/overview/archive",
            {"reviewId": private_rid, "archived": True},
            rid=ordinary_rid,
        )
        self.assertEqual(s, 200, rev_arch)
        s, rev_unarch = self.request(
            ordinary_port,
            "POST",
            "/api/overview/archive",
            {"reviewId": private_rid, "archived": False},
            rid=ordinary_rid,
        )
        self.assertEqual(s, 200, rev_unarch)

        # 隐私审阅的 workspace 为 vault，且不包含普通审阅
        s, priv_ws = self.request(priv_port, "GET", "/api/overview?scope=workspace")
        self.assertEqual(s, 200, priv_ws)
        self.assertEqual(priv_ws["workspace"], "vault")
        self.assertEqual(priv_ws["workspaceKind"], "vault")
        self.assertEqual([r["reviewId"] for r in priv_ws["reviews"]], [private_rid])

        s, priv_stop_ord = self.request(
            priv_port, "POST", "/api/overview/stop", {"reviewId": ordinary_rid, "scope": "workspace"}, rid=private_rid
        )
        self.assertEqual(s, 404, priv_stop_ord)
        self.assertEqual(priv_stop_ord["code"], "overview-review-out-of-scope")

        # 3) 首页静态页面文件与首页日志绝不含隐私审阅信息或任何审阅数据
        page_html = (self.home / ".overview-home.html").read_text(encoding="utf-8")
        for token in (private_rid, ordinary_rid, self.PRIVATE_NAME, self.ORDINARY_NAME, private_dir.name):
            self.assertNotIn(token, page_html)
        self.assert_no_external_trace(private_rid, self.PRIVATE_NAME, private_dir.name, str(private_dir))

    def test_vault_lock_reports_busy_volume_and_keeps_unlocked(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        self.addCleanup(self.run_ae, "vault", "lock")
        self.env["AE_VAULT_FAKE_BUSY"] = "1"
        _, home_port, host_id = self.start_overview_home()
        s, body = self.request(home_port, "POST", "/api/vault/lock", {}, host_id=host_id)
        self.assertEqual(s, 409, body)
        self.assertEqual(body["code"], "busy")
        self.assertIn("未能上锁", body["error"])
        self.assertEqual(body["vault"]["state"], "unlocked")
        self.env["AE_VAULT_FAKE_BUSY"] = "0"
        self.assert_status(exists=True, unlocked=True)

    def test_overview_home_page_wires_vault_panel_disclosure_and_filter_without_data(self):
        _, home_port, _host_id = self.start_overview_home()
        status, headers, raw = self.raw_request(home_port, "GET", "/", headers={"Host": f"127.0.0.1:{home_port}"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertNotIn("access-control-allow-origin", headers)
        html_text = raw.decode("utf-8")
        for marker in (
            'id="overviewVault"',
            'id="overviewVaultStatus"',
            'id="overviewVaultUnlockForm"',
            'id="overviewVaultPassword"',
            'id="overviewVaultLock"',
            'id="overviewVaultLockFailures"',
            'id="overviewVaultNoticeBtn"',
            'id="overviewVaultNoticeDialog"',
            'id="overviewWorkspaceFilter"',
            "/api/vault/unlock",
            "/api/vault/lock",
            'data-href="vault.notice.docUrl"',
            "viewer.overview.privateBadge",
            "viewer.overview.vault.locked",
            "viewer.overview.vault.unlocked",
            "viewer.overview.vault.noticeShort",
        ):
            self.assertIn(marker, html_text, f"总览首页页面缺少 {marker}")

    def test_overview_home_server_error_log_omits_exception_details(self):
        old_env = os.environ.get("AE_HOME")
        os.environ["AE_HOME"] = str(self.home)
        self.addCleanup(os.environ.__setitem__, "AE_HOME", old_env)
        import build_viewer
        import ledger
        import serve
        import threading

        self.home.mkdir(parents=True, exist_ok=True)
        host_id = ledger.overview_host_id()
        build_viewer.build_overview_home(self.home, host_id=host_id)
        srv = serve.ReviewServer(None, 0, home_id=host_id, log_to_file=True)
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        secret_path = "/mount.noindex/SecretPrivateReview/notes.json"
        with mock.patch.object(review_overview, "snapshot", side_effect=OSError(f"boom {secret_path}")):
            s, _, raw = self.raw_request(srv.port, "GET", "/api/overview", headers={"Host": f"127.0.0.1:{srv.port}"})
        self.assertEqual(s, 500, raw)
        self.assertNotIn(secret_path.encode(), raw)
        log_text = (self.home / ledger.OVERVIEW_LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("OSError", log_text)
        self.assertNotIn(secret_path, log_text)
        self.assertNotIn("SecretPrivateReview", log_text)


if __name__ == "__main__":
    unittest.main()
