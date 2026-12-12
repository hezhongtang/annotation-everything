"""隐私审阅的页面与服务保护、卷内临时区与外部程序拒绝测试（#235）。"""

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
from pathlib import Path

_ISOLATED_HOME = tempfile.mkdtemp(prefix="ae-vault-prot-home-")
os.environ["AE_HOME"] = _ISOLATED_HOME  # 满足台账隔离契约；各用例在 setUp 内另设独立 AE_HOME
atexit.register(shutil.rmtree, _ISOLATED_HOME, True)

import host_isolation
from tests.test_vault_cli import AE, _VaultCLITestCase

host_isolation.require_for_module(__name__)

ROOT = AE.parent
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
sys.path.insert(0, str(ROOT / "fixtures" / "pptx"))
sys.path.insert(0, str(ROOT / "fixtures" / "docx"))

from fake_tools import write_python_tool  # noqa: E402
import make_pptx  # noqa: E402
import make_word_native  # noqa: E402
from tests.test_video_review import synthetic_mp4  # noqa: E402

PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试使用 POSIX 终端")
class VaultProtectionTests(_VaultCLITestCase):
    PASSWORD = "synthetic-vault-protection-test"
    SECRET_NAME = "Synthetic Confidential Matter 235"

    def setUp(self):
        super().setUp()
        self.obs_tmp = self.root / "observed-sys-tmp"
        self.obs_tmp.mkdir(mode=0o700)

    def unlock(self):
        code, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", self.PASSWORD)])
        self.assertEqual(code, 0, output)

    def cli(self, script: str, *args, env: dict[str, str] | None = None, timeout: int = 20):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / script), *map(str, args)],
            env=self.env if env is None else env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def env_with_observed_tmp(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(self.env)
        env["TMPDIR"] = str(self.obs_tmp)
        env["TEMP"] = str(self.obs_tmp)
        env["TMP"] = str(self.obs_tmp)
        if extra:
            env.update(extra)
        return env

    def make_html_report(self, name: str = "report.html") -> Path:
        source = self.root / "inputs" / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(
            "<!doctype html><title>Synthetic Confidential Title</title>"
            '<section class="page" data-page="1" data-key="p1">'
            "<h2>Sensitive Heading</h2><p>Synthetic private paragraph body</p></section>",
            encoding="utf-8",
        )
        return source

    def build_review(self, source: Path, directory: Path, *args, env: dict[str, str] | None = None):
        return self.cli("build_viewer.py", "--report", source, "--out", directory, "--no-scan-skills", *args, env=env)

    def start_server(self, *args, env: dict[str, str] | None = None):
        process = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "serve.py"), *map(str, args), "--no-open"],
            env=self.env if env is None else env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_server, process)
        output = bytearray()
        port = None
        deadline = time.monotonic() + 6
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
                    status, _, _ = self.raw_request(port, "GET", "/api/health")
                    if status == 200:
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

    def raw_request(self, port: int, method: str, path: str, body=None, rid: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        headers = {"Origin": f"http://127.0.0.1:{port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if rid:
            headers["X-AE-Review"] = rid
        try:
            payload = json.dumps(body) if body is not None else None
            conn.request(method, path, payload, headers)
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, data
        finally:
            conn.close()

    def assert_no_external_trace(self, *markers: str):
        excluded = (self.mount, self.home / "vault.sparsebundle")
        for path in self.home.rglob("*"):
            if any(path.is_relative_to(root) for root in excluded):
                continue
            with self.subTest(path=path.relative_to(self.home)):
                for marker in markers:
                    self.assertNotIn(marker, str(path.relative_to(self.home)))
                    if path.is_file():
                        self.assertNotIn(marker.encode(), path.read_bytes())

    # ── Slice 1: HTTP 响应头、页面隐私标记与卷内服务日志 ───────────────────────────

    def test_private_review_http_no_store_privacy_marker_and_in_vault_logs(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_html_report()
        env = self.env_with_observed_tmp()

        private_dir = self.mount / "private-http-review"
        ordinary_dir = self.root / "ordinary-http-review"
        b_priv = self.build_review(source, private_dir, "--name", self.SECRET_NAME, "--locale", "zh-CN", env=env)
        self.assertEqual(b_priv.returncode, 0, b_priv.stdout + b_priv.stderr)
        b_ord = self.build_review(source, ordinary_dir, "--name", "Ordinary Review", "--locale", "zh-CN", env=env)
        self.assertEqual(b_ord.returncode, 0, b_ord.stdout + b_ord.stderr)

        priv_rid = json.loads((private_dir / "review.json").read_text(encoding="utf-8"))["reviewId"]
        ord_rid = json.loads((ordinary_dir / "review.json").read_text(encoding="utf-8"))["reviewId"]

        priv_proc, priv_port = self.start_server(priv_rid, "--debug", env=env)
        ord_proc, ord_port = self.start_server(ord_rid, env=env)

        # 隐私审阅所有响应均带 Cache-Control: no-store
        for method, path, body in (
            ("GET", "/", None),
            ("GET", "/index.html", None),
            ("GET", "/favicon.ico", None),
            ("GET", "/api/health", None),
            ("GET", "/api/notes", None),
            ("GET", "/api/handoff", None),
            ("GET", "/nonexistent", None),
            (
                "POST",
                "/api/notes",
                {"page": 1, "target": "报告", "text": "Synthetic private note"},
            ),
        ):
            with self.subTest(method=method, path=path):
                status, headers, _data = self.raw_request(priv_port, method, path, body=body, rid=priv_rid)
                self.assertIn("no-store", headers.get("cache-control", "").lower())
                if path != "/nonexistent":
                    self.assertLess(status, 400)

        # 隐私审阅页面注入隐私标记，且 <title> 固定为「隐私审阅」不泄露真实审阅名
        status, _h, priv_html_bytes = self.raw_request(priv_port, "GET", "/")
        self.assertEqual(status, 200)
        priv_html = priv_html_bytes.decode("utf-8")
        self.assertIn('<meta name="ae-private" content="1">', priv_html)
        self.assertIn("<title>隐私审阅</title>", priv_html)
        self.assertNotIn(f"<title>{self.SECRET_NAME}</title>", priv_html)
        self.assertNotIn("<title>Synthetic Confidential Title</title>", priv_html)

        # 隐私审阅 API 带明确隐私标记
        _, _, priv_health_bytes = self.raw_request(priv_port, "GET", "/api/health")
        priv_health = json.loads(priv_health_bytes)
        self.assertIs(priv_health.get("private"), True)
        _, _, priv_notes_bytes = self.raw_request(priv_port, "GET", "/api/notes", rid=priv_rid)
        priv_notes = json.loads(priv_notes_bytes)
        self.assertIs(priv_notes.get("private"), True)

        # 普通审阅页面与 API 不带隐私标记，保持原响应不变
        _, _, ord_html_bytes = self.raw_request(ord_port, "GET", "/")
        ord_html = ord_html_bytes.decode("utf-8")
        self.assertNotIn('<meta name="ae-private"', ord_html)
        self.assertIn("<title>Synthetic Confidential Title</title>", ord_html)
        _, _, ord_health_bytes = self.raw_request(ord_port, "GET", "/api/health")
        self.assertNotIn("private", json.loads(ord_health_bytes))
        _, _, ord_notes_bytes = self.raw_request(ord_port, "GET", "/api/notes", rid=ord_rid)
        self.assertNotIn("private", json.loads(ord_notes_bytes))

        # 英文隐私审阅页面 <title> 为 Private review
        en_priv_dir = self.mount / "private-en-review"
        b_en = self.build_review(source, en_priv_dir, "--name", self.SECRET_NAME, "--locale", "en", env=env)
        self.assertEqual(b_en.returncode, 0, b_en.stdout + b_en.stderr)
        en_html = (en_priv_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="ae-private" content="1">', en_html)
        self.assertIn("<title>Private review</title>", en_html)

        # 隐私审阅服务日志写在卷内，绝不写到 AE_HOME 或系统临时目录
        self.stop_server(priv_proc)
        self.stop_server(ord_proc)
        priv_log = private_dir / "server.log"
        self.assertTrue(priv_log.is_file(), "隐私审阅服务日志应写在卷内审阅目录")
        self.assertIn("add ", priv_log.read_text(encoding="utf-8"))
        self.assert_no_external_trace(priv_rid, self.SECRET_NAME, "private-http-review", "server.log")
        self.assertEqual(list(self.obs_tmp.iterdir()), [], "系统临时目录在隐私审阅服务期间应保持为空")

    def test_serve_injects_privacy_marker_even_for_unrebuilt_html_in_vault(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_html_report()
        private_dir = self.mount / "private-legacy-html"
        built = self.build_review(source, private_dir, "--name", self.SECRET_NAME, "--locale", "zh-CN")
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)

        # 模拟未经隐私标记重建的旧 index.html
        index_path = private_dir / "index.html"
        raw = index_path.read_text(encoding="utf-8")
        tampered = raw.replace('<meta name="ae-private" content="1">', "").replace(
            "<title>隐私审阅</title>", f"<title>{self.SECRET_NAME}</title>"
        )
        index_path.write_text(tampered, encoding="utf-8")

        rid = json.loads((private_dir / "review.json").read_text(encoding="utf-8"))["reviewId"]
        proc, port = self.start_server(rid)
        try:
            status, headers, body = self.raw_request(port, "GET", "/")
            self.assertEqual(status, 200)
            self.assertIn("no-store", headers.get("cache-control", "").lower())
            text = body.decode("utf-8")
            self.assertIn('<meta name="ae-private" content="1">', text)
            self.assertIn("<title>隐私审阅</title>", text)
            self.assertNotIn(f"<title>{self.SECRET_NAME}</title>", text)
        finally:
            self.stop_server(proc)

    def make_fake_pptx_tools(self) -> tuple[Path, dict[str, Path]]:
        """构造会向当前进程 TMPDIR 写入探针并校验 TMPDIR 位于卷内 .tmp 的假渲染工具链。"""
        bin_dir = self.root / "fake-bin"
        bin_dir.mkdir(exist_ok=True)
        vault_tmp = str((self.mount / ".tmp").resolve())
        pdf = self.root / "synthetic.pdf"
        pdf.write_bytes(
            b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 960 540] >>\nendobj\n"
            b"trailer\n<< /Size 4 /Root 1 0 R >>\n%%EOF\n"
        )
        check_tmp = (
            "import os, tempfile\n"
            "from pathlib import Path\n"
            f"expected = Path({vault_tmp!r}).resolve()\n"
            "for var in ('TMPDIR', 'TEMP', 'TMP'):\n"
            "    val = os.environ.get(var, '')\n"
            "    if not val or not Path(val).resolve().is_relative_to(expected):\n"
            "        raise SystemExit(f'bad {var}={val!r}, expected under {expected}')\n"
            "fd, probe = tempfile.mkstemp(prefix='tool-probe-')\n"
            "os.close(fd)\n"
        )
        soffice = write_python_tool(
            bin_dir,
            "soffice",
            (
                "import shutil, sys\n"
                "if '--version' in sys.argv:\n"
                "    print('LibreOffice 24.8.4.2')\n"
                "    raise SystemExit(0)\n" + check_tmp + "outdir = Path(sys.argv[sys.argv.index('--outdir') + 1])\n"
                "stem = Path(sys.argv[-1]).stem\n"
                f"shutil.copyfile({str(pdf)!r}, outdir / (stem + '.pdf'))\n"
            ),
        )
        pdftoppm = write_python_tool(
            bin_dir,
            "pdftoppm",
            (
                "import sys\n"
                "if '--version' in sys.argv:\n"
                "    print('pdftoppm version 24.08.0')\n"
                "    raise SystemExit(0)\n" + check_tmp + "prefix = Path(sys.argv[-1])\n"
                f"png = {PNG_1PX!r}\n"
                "for idx in (1, 2):\n"
                "    (prefix.parent / f'{prefix.name}-{idx}.png').write_bytes(png)\n"
            ),
        )
        pdffonts = write_python_tool(
            bin_dir,
            "pdffonts",
            (
                check_tmp
                + "print('name                                 type              encoding         emb sub uni object ID')\n"
                "print('------------------------------------ ----------------- ---------------- --- --- --- ---------')\n"
            ),
        )
        fc_list = write_python_tool(
            bin_dir,
            "fc-list",
            "print('PingFang SC')\nprint('Helvetica')\n",
        )
        return bin_dir, {"soffice": soffice, "pdftoppm": pdftoppm, "pdffonts": pdffonts, "fc-list": fc_list}

    # ── Slice 2: 卷内临时区 .tmp、解锁/上锁清空、转换与编辑不写系统临时目录 ──────────

    def test_vault_tmp_cleared_on_lock_and_unlock(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        # 1. 上锁时清空卷内 .tmp
        tmp_dir = self.mount / ".tmp"
        stale = tmp_dir / "nested-lock" / "secret-temp.txt"
        stale.parent.mkdir(parents=True)
        stale.write_text("stale before lock", encoding="utf-8")

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        contents_tmp = self.home / "vault.sparsebundle" / "contents" / ".tmp"
        if contents_tmp.exists():
            self.assertEqual(list(contents_tmp.iterdir()), [], "上锁后卷内 .tmp 应已清空")

        # 2. 模拟异常退出后镜像内残留 .tmp，解锁时清空
        leftover = contents_tmp / "nested-unlock" / "crash-leftover.txt"
        leftover.parent.mkdir(parents=True, exist_ok=True)
        leftover.write_text("stale before unlock", encoding="utf-8")

        self.unlock()
        if tmp_dir.exists():
            self.assertEqual(list(tmp_dir.iterdir()), [], "解锁后卷内 .tmp 应已清空")

    def test_vault_tmp_symlink_is_removed_without_touching_its_target(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")
        (self.mount / ".tmp").symlink_to(outside, target_is_directory=True)

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        self.assert_status(exists=True, unlocked=False)
        self.assertFalse(os.path.lexists(self.home / "vault.sparsebundle" / "contents" / ".tmp"))
        self.assertEqual((outside / "keep.txt").read_text(encoding="utf-8"), "keep")

    @unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0, "root 不受目录权限限制")
    def test_unlock_relocks_when_the_vault_tmp_cannot_be_cleared(self):
        self.create_vault(self.PASSWORD)
        stuck = self.home / "vault.sparsebundle" / "contents" / ".tmp" / "stuck"
        stuck.mkdir(parents=True)
        (stuck / "leftover.txt").write_text("leftover", encoding="utf-8")
        stuck.chmod(0o500)
        self.addCleanup(lambda: stuck.exists() and stuck.chmod(0o700))

        code, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", self.PASSWORD)])
        self.assertNotEqual(code, 0, output)
        self.assert_status(exists=True, unlocked=False)
        self.assertFalse((self.home / ".vault-daemon.json").exists())

        stuck.chmod(0o700)
        self.unlock()
        self.assertFalse((self.mount / ".tmp").exists())

    def test_private_pptx_and_docx_render_and_edit_never_touch_system_tmpdir(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        bin_dir, tools = self.make_fake_pptx_tools()
        env = self.env_with_observed_tmp(
            {
                "PATH": f"{bin_dir}{os.pathsep}{self.env.get('PATH', os.environ.get('PATH', ''))}",
                "AE_SOFFICE": str(tools["soffice"]),
                "AE_PDFTOPPM": str(tools["pdftoppm"]),
            }
        )

        # 1. PPTX 构建（pptx_report.parts + soffice/pdftoppm/pdffonts）
        pptx_src = make_pptx.build_sample(self.root / "inputs" / "private-deck.pptx")
        pptx_review = self.mount / "private-pptx-review"
        built_pptx = self.build_review(pptx_src, pptx_review, "--name", "Private Deck", env=env)
        self.assertEqual(built_pptx.returncode, 0, built_pptx.stdout + built_pptx.stderr)
        self.assertEqual(list(self.obs_tmp.iterdir()), [], "构建隐私 PPTX 审阅不得在系统临时目录创建文件")

        # 2. pptx_render.py 渲染卷内 PPTX
        manifest = json.loads((pptx_review / "review.json").read_text(encoding="utf-8"))
        in_vault_pptx = (pptx_review / manifest["sources"]["report"]).resolve()
        render_out = self.mount / "rendered-pages"
        rendered = self.cli("pptx_render.py", in_vault_pptx, "--out-dir", render_out, "--json", env=env)
        self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
        self.assertEqual(json.loads(rendered.stdout)["status"], "ok")
        self.assertEqual(list(self.obs_tmp.iterdir()), [], "pptx_render.py 渲染卷内 PPTX 不得使用系统临时目录")

        # 3. pptx_edit.py 编辑暂存（走 _read_model 与写回暂存）
        slide0 = manifest["pptx"]["slides"][0]
        el0 = slide0["elements"][0]
        ops_file = self.mount / "ops.json"
        ops_file.write_text(
            json.dumps(
                {
                    "v": 1,
                    "ops": [
                        {
                            "id": "op1",
                            "slide": slide0["key"],
                            "target": {
                                "key": el0["key"],
                                "id": str(el0["id"] or ""),
                                "name": el0.get("name", ""),
                                "kind": el0["kind"],
                                "z": el0.get("z", 0),
                                "digest": el0["evidenceDigest"],
                            },
                            "aspect": "geometry",
                            "unit": "normalized",
                            "set": {"y": 0.25},
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        edited_pptx = self.cli("pptx_edit.py", "ops", pptx_review, "--ops", ops_file, "--json", env=env)
        self.assertEqual(edited_pptx.returncode, 0, edited_pptx.stdout + edited_pptx.stderr)
        self.assertEqual(list(self.obs_tmp.iterdir()), [], "pptx_edit.py 编辑隐私 PPTX 不得使用系统临时目录")

        # 4. DOCX 构建与 docx_edit.py 回写暂存
        docx_src = make_word_native.build(self.root / "inputs" / "private-contract.docx", "VAULT-DOCX")
        docx_review = self.mount / "private-docx-review"
        built_docx = self.build_review(docx_src, docx_review, "--name", "Private Contract", env=env)
        self.assertEqual(built_docx.returncode, 0, built_docx.stdout + built_docx.stderr)
        self.assertEqual(list(self.obs_tmp.iterdir()), [], "构建隐私 DOCX 审阅不得使用系统临时目录")

        edited_docx = self.cli(
            "docx_edit.py",
            "replace",
            docx_review,
            "--paragraph",
            "1",
            "--from",
            "VAULT-DOCX",
            "--to",
            "VAULT-DOCX-EDITED",
            "--allow-untracked",
            "--json",
            env=env,
        )
        self.assertEqual(edited_docx.returncode, 0, edited_docx.stdout + edited_docx.stderr)
        self.assertEqual(list(self.obs_tmp.iterdir()), [], "docx_edit.py 回写隐私 DOCX 不得使用系统临时目录")

        # 5. 上锁后卷内 .tmp 清空，系统临时目录仍为空
        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        contents_tmp = self.home / "vault.sparsebundle" / "contents" / ".tmp"
        if contents_tmp.exists():
            self.assertEqual(list(contents_tmp.iterdir()), [])
        self.assertEqual(list(self.obs_tmp.iterdir()), [])

    # ── Slice 3: 拒绝卷外留痕外部程序 + HTML/DOCX/PPTX/MP4 直用 ────────────────────

    def test_private_review_refuses_word_taskpane_open_word_and_word_context(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        docx_src = make_word_native.build(self.root / "inputs" / "private-word.docx", "WORD-REFUSE")
        docx_review = self.mount / "private-word-review"
        built = self.build_review(docx_src, docx_review, "--name", "Private Word")
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        manifest = json.loads((docx_review / "review.json").read_text(encoding="utf-8"))
        in_vault_docx = (docx_review / manifest["sources"]["report"]).resolve()

        dummy_cert = self.root / "dummy.crt"
        dummy_key = self.root / "dummy.key"
        dummy_cert.write_text("dummy", encoding="utf-8")
        dummy_key.write_text("dummy", encoding="utf-8")

        # 1. word_taskpane.py 无 --open-word 与带 --open-word 均拒绝并给出固定原因
        for extra_args in ((), ("--open-word",)):
            with self.subTest(extra_args=extra_args):
                res = self.cli(
                    "word_taskpane.py",
                    docx_review,
                    "--document",
                    in_vault_docx,
                    "--cert",
                    dummy_cert,
                    "--key",
                    dummy_key,
                    *extra_args,
                )
                self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("private-word", res.stderr)
                self.assertIn("隐私审阅不支持 Word 原生审阅", res.stderr)

        # 2. 英文环境下返回英文固定原因
        en_env = {**self.env, "AE_LOCALE": "en"}
        res_en = self.cli(
            "word_taskpane.py",
            docx_review,
            "--document",
            in_vault_docx,
            "--cert",
            dummy_cert,
            "--key",
            dummy_key,
            "--open-word",
            env=en_env,
        )
        self.assertNotEqual(res_en.returncode, 0, res_en.stdout + res_en.stderr)
        self.assertIn("private-word", res_en.stderr)
        self.assertIn("Native Word review is unavailable for private reviews", res_en.stderr)

        # 3. 直接调用 word_taskpane.open_in_word 对卷内文档拒绝
        open_check = subprocess.run(
            [
                sys.executable,
                "-c",
                f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
                f"import word_taskpane; from pathlib import Path; "
                f"word_taskpane.open_in_word(Path({str(in_vault_docx)!r}))",
            ],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(open_check.returncode, 0)
        self.assertIn("private-word", open_check.stderr)

        # 4. word_context.py return 拒绝隐私审阅
        receipt = self.mount / "word-receipt.json"
        receipt.write_text(json.dumps({"summary": "ok", "suggestions": []}), encoding="utf-8")
        ctx_res = self.cli("word_context.py", "return", docx_review, "--batch", "1", "--input", receipt)
        self.assertNotEqual(ctx_res.returncode, 0, ctx_res.stdout + ctx_res.stderr)
        self.assertIn("private-word", ctx_res.stderr)

    def test_private_review_refuses_video_source_project_and_engine_render_while_allowing_mp4(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        env = self.env_with_observed_tmp()

        # 1. 源工程目录构建隐私审阅被拒绝（固定原因 private-engine）
        ext_project = self.root / "ext-remotion-project"
        ext_project.mkdir()
        (ext_project / "package.json").write_text('{"dependencies":{"remotion":"4.0.0"}}', encoding="utf-8")
        vault_video_from_dir = self.mount / "private-video-from-project"
        refused_dir = self.build_review(ext_project, vault_video_from_dir, "--locale", "zh-CN", env=env)
        self.assertNotEqual(refused_dir.returncode, 0, refused_dir.stdout + refused_dir.stderr)
        self.assertIn("private-engine", refused_dir.stderr)
        self.assertIn("隐私审阅不支持源工程渲染", refused_dir.stderr)

        refused_dir_en = self.build_review(ext_project, vault_video_from_dir, "--locale", "en", env=env)
        self.assertNotEqual(refused_dir_en.returncode, 0)
        self.assertIn("private-engine", refused_dir_en.stderr)
        self.assertIn("Source project rendering is unavailable for private reviews", refused_dir_en.stderr)

        # 2. 卷内源工程目录无论是 inspect、resolve_source 还是构建到卷外都被拒绝
        vault_project = self.mount / "vault-remotion-project"
        vault_project.mkdir()
        (vault_project / "package.json").write_text('{"dependencies":{"remotion":"4.0.0"}}', encoding="utf-8")

        inspected = self.cli("video_engines.py", "inspect", vault_project, env=env)
        self.assertNotEqual(inspected.returncode, 0, inspected.stdout + inspected.stderr)
        self.assertIn("private-engine", inspected.stdout + inspected.stderr)

        refused_out = self.build_review(vault_project, self.root / "ordinary-from-vault-proj", env=env)
        self.assertNotEqual(refused_out.returncode, 0)
        self.assertIn("private-engine", refused_out.stderr)

        # 3. MP4 携带源工程选项给隐私审阅也拒绝
        mp4_path = self.root / "inputs" / "private-cut.mp4"
        mp4_path.parent.mkdir(parents=True, exist_ok=True)
        mp4_bytes = synthetic_mp4(frames=120, fps=30, width=640, height=360)
        mp4_path.write_bytes(mp4_bytes)

        vault_video = self.mount / "private-mp4-review"
        refused_flag = self.build_review(mp4_path, vault_video, "--video-composition", "Main", env=env)
        self.assertNotEqual(refused_flag.returncode, 0)
        self.assertIn("private-engine", refused_flag.stderr)

        # 4. MP4 直接登记为隐私审阅照常可用
        built_mp4 = self.build_review(mp4_path, vault_video, "--name", "Private Video Cut", env=env)
        self.assertEqual(built_mp4.returncode, 0, built_mp4.stdout + built_mp4.stderr)
        video_manifest = json.loads((vault_video / "review.json").read_text(encoding="utf-8"))
        vrid = video_manifest["reviewId"]

        proc, port = self.start_server(vrid, env=env)
        try:
            # 媒体版本、视频流与帧批注全部可用且带 no-store
            st_ver, h_ver, b_ver = self.raw_request(port, "GET", "/api/video/versions", rid=vrid)
            self.assertEqual(st_ver, 200, b_ver)
            self.assertIn("no-store", h_ver.get("cache-control", "").lower())
            self.assertEqual(json.loads(b_ver)["video"]["currentVersionId"], "V1")

            st_media, h_media, b_media = self.raw_request(port, "GET", f"/api/video/{vrid}/versions/V1/media", rid=vrid)
            self.assertEqual(st_media, 200)
            self.assertIn("no-store", h_media.get("cache-control", "").lower())
            self.assertEqual(b_media, mp4_bytes)

            st_note, h_note, b_note = self.raw_request(
                port,
                "POST",
                "/api/notes",
                body={
                    "page": 1,
                    "target": "报告",
                    "text": "Private frame note",
                    "video": {
                        "v": 1,
                        "versionId": "V1",
                        "fps": 30,
                        "timebase": {"num": 1, "den": 30},
                        "frames": 120,
                        "videoWidth": 640,
                        "videoHeight": 360,
                        "frame": 15,
                    },
                },
                rid=vrid,
            )
            self.assertEqual(st_note, 201, b_note)
            self.assertIn("no-store", h_note.get("cache-control", "").lower())

            # 5. 隐私审阅的源工程关联 HTTP 接口拒绝写入，查询返回 disabled
            st_get, h_get, b_get = self.raw_request(port, "GET", "/api/video/source-project", rid=vrid)
            self.assertEqual(st_get, 200, b_get)
            self.assertIn("no-store", h_get.get("cache-control", "").lower())
            get_obj = json.loads(b_get)
            self.assertIsNone(get_obj.get("sourceProject"))
            self.assertIs(get_obj.get("disabled"), True)
            self.assertEqual(get_obj.get("reason"), "private-source-project")

            st_link, h_link, b_link = self.raw_request(
                port,
                "POST",
                "/api/video/source-project",
                body={"engine": "remotion", "root": str(ext_project), "entry": {"id": "Main"}},
                rid=vrid,
            )
            self.assertEqual(st_link, 403, b_link)
            self.assertIn("no-store", h_link.get("cache-control", "").lower())
            self.assertEqual(json.loads(b_link).get("code"), "private-source-project")

            st_conf, h_conf, b_conf = self.raw_request(
                port,
                "POST",
                "/api/video/source-project/confirm",
                body={"proposalRevision": "0" * 64},
                rid=vrid,
            )
            self.assertEqual(st_conf, 403, b_conf)
            self.assertIn("no-store", h_conf.get("cache-control", "").lower())
            self.assertEqual(json.loads(b_conf).get("code"), "private-source-project")
        finally:
            self.stop_server(proc)

        # 6. video_source.local_project_link 拒绝卷内源工程根
        src_check = subprocess.run(
            [
                sys.executable,
                "-c",
                f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
                f"import video_source; "
                f"video_source.local_project_link({{'currentVersionId':'V1','versions':[{{'versionId':'V1'}}]}}, "
                f"engine='remotion', root={str(vault_project)!r}, entry={{'id':'Main'}}, by='page')",
            ],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(src_check.returncode, 0)
        self.assertIn("隐私审阅不支持源工程关联", src_check.stderr)
        self.assertEqual(list(self.obs_tmp.iterdir()), [])

    def test_private_docx_and_pptx_reviews_serve_and_annotate_normally(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        bin_dir, tools = self.make_fake_pptx_tools()
        env = self.env_with_observed_tmp(
            {
                "PATH": f"{bin_dir}{os.pathsep}{self.env.get('PATH', os.environ.get('PATH', ''))}",
                "AE_SOFFICE": str(tools["soffice"]),
                "AE_PDFTOPPM": str(tools["pdftoppm"]),
            }
        )
        docx_src = make_word_native.build(self.root / "inputs" / "ok-docx.docx", "SERVE-OK")
        pptx_src = make_pptx.build_sample(self.root / "inputs" / "ok-pptx.pptx")
        for kind, src in (("docx", docx_src), ("pptx", pptx_src)):
            with self.subTest(kind=kind):
                review_dir = self.mount / f"private-{kind}-ok"
                built = self.build_review(src, review_dir, "--name", f"Private {kind}", env=env)
                self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
                rid = json.loads((review_dir / "review.json").read_text(encoding="utf-8"))["reviewId"]
                proc, port = self.start_server(rid, env=env)
                try:
                    st, hdrs, body = self.raw_request(port, "GET", "/")
                    self.assertEqual(st, 200)
                    self.assertIn("no-store", hdrs.get("cache-control", "").lower())
                    self.assertIn(b'<meta name="ae-private" content="1">', body)
                    st_add, _, _ = self.raw_request(
                        port, "POST", "/api/notes", body={"page": 1, "target": "报告", "text": f"note-{kind}"}, rid=rid
                    )
                    self.assertEqual(st_add, 201)
                finally:
                    self.stop_server(proc)
        self.assertEqual(list(self.obs_tmp.iterdir()), [])

    # ── Slice 4: 前端浏览器保护（无 localStorage/sessionStorage、标题、beforeunload、file:// 阻断） ──

    @unittest.skipUnless(shutil.which("node"), "frontend runtime contract test requires Node.js")
    @unittest.skipUnless(shutil.which("node"), "需要 node 执行对照页脚本")
    def test_private_page_opened_as_a_file_shows_only_the_notice(self):
        self.create_vault(self.PASSWORD)
        self.unlock()
        source = self.make_html_report()
        script_file = self.root / "inputs" / "script.md"
        script_file.write_text(
            "# 讲稿前言\n\nSecret intro line\n\n### 第 1 页｜秘密讲稿\n\n**讲法**：Secret speaker talking point\n",
            encoding="utf-8",
        )
        zh_dir = self.mount / "private-js-zh"
        en_dir = self.mount / "private-js-en"
        self.assertEqual(
            self.build_review(
                source, zh_dir, "--script", script_file, "--name", self.SECRET_NAME, "--locale", "zh-CN"
            ).returncode,
            0,
        )
        self.assertEqual(
            self.build_review(
                source, en_dir, "--script", script_file, "--name", self.SECRET_NAME, "--locale", "en"
            ).returncode,
            0,
        )

        # 用轻量 Node DOM + Storage spy 执行真实 index.html 的脚本，只验证 file:// 拦截；
        # 服务模式的存储、标题与关页提醒由浏览器场景 vault-private-review 覆盖。
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const [htmlPath, protocol] = process.argv.slice(2);
const html = fs.readFileSync(htmlPath, "utf8");
const isPrivateMeta = /<meta\s+name="ae-private"\s+content="1"\s*\/?>/i.test(html);
const titleMatch = html.match(/<title>([\s\S]*?)<\/title>/i);
const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/i);
if (!scriptMatch) throw new Error("missing inline script");

const storageTouches = [];
const makeSpyStorage = (name) => new Proxy({}, {
  get(_t, prop) {
    storageTouches.push(`${name}.${String(prop)}`);
    if (prop === "length") return 0;
    return () => null;
  },
  set(_t, prop) {
    storageTouches.push(`${name}.set.${String(prop)}`);
    return true;
  },
});

class FakeClassList {
  constructor() { this.set = new Set(); }
  add(...xs) { xs.forEach(x => this.set.add(x)); }
  remove(...xs) { xs.forEach(x => this.set.delete(x)); }
  toggle(x, force) {
    const on = force === undefined ? !this.set.has(x) : Boolean(force);
    if (on) this.set.add(x); else this.set.delete(x);
    return on;
  }
  contains(x) { return this.set.has(x); }
}

class FakeElement {
  constructor(tag, id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.className = "";
    this.classList = new FakeClassList();
    this.style = {};
    this.dataset = {};
    this.attributes = [];
    this.children = [];
    this.options = [];
    this.listeners = new Map();
    this.value = "";
    this._text = "";
    this._html = "";
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientWidth = 1000;
    this.clientHeight = 700;
    this.shadowRoot = null;
  }
  get textContent() {
    if (this.children.length) return this._text + this.children.map(c => c.textContent).join("\n");
    return this._text;
  }
  set textContent(v) { this._text = String(v ?? ""); this.children = []; }
  get innerHTML() { return this._html; }
  set innerHTML(v) { this._html = String(v ?? ""); }
  setAttribute(k, v) { this.attributes.push({ name: k, value: String(v) }); }
  getAttribute(k) { const a = this.attributes.find(x => x.name === k); return a ? a.value : null; }
  appendChild(ch) { this.children.push(ch); if (ch.tagName === "OPTION") this.options.push(ch); return ch; }
  append(...chs) { chs.forEach(c => this.children.push(typeof c === "string" ? Object.assign(new FakeElement("span"), { _text: c }) : c)); }
  replaceChildren(...chs) { this._text = ""; this._html = ""; this.children = []; this.append(...chs); }
  remove() {}
  focus() {}
  blur() {}
  select() {}
  contains() { return false; }
  closest() { return null; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 1000, height: 700, right: 1000, bottom: 700 }; }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatch(type, evt = {}) {
    (this.listeners.get(type) || []).forEach(fn => fn(evt));
  }
  querySelector(sel) {
    if (sel && /data-analysis-tab|data-sel=|data-msg/.test(sel)) return new FakeElement("button");
    return null;
  }
  querySelectorAll() { return []; }
  attachShadow() {
    this.shadowRoot = {
      innerHTML: "",
      getElementById: () => new FakeElement("div"),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: () => {},
    };
    return this.shadowRoot;
  }
}

const byId = new Map();
const getEl = (id) => {
  if (!byId.has(id)) {
    const el = new FakeElement(id === "localePick" || id === "ntarget" || id === "jump" || id === "overviewScope" ? "select" : "div", id);
    if (id === "localePick") {
      el.options = [{ value: "auto", textContent: "" }, { value: "zh-CN", textContent: "" }, { value: "en", textContent: "" }];
      el.value = "zh-CN";
    }
    if (id === "ntarget") {
      el.options = [{ value: "报告", textContent: "" }, { value: "讲稿", textContent: "" }, { value: "报告和讲稿", textContent: "" }];
      el.value = "报告";
    }
    byId.set(id, el);
  }
  return byId.get(id);
};

const winListeners = new Map();
const body = new FakeElement("body");
const doc = {
  title: titleMatch ? titleMatch[1] : "",
  documentElement: { lang: "zh-CN" },
  body,
  hidden: false,
  activeElement: null,
  getElementById: getEl,
  createElement: (tag) => new FakeElement(tag),
  querySelector: (sel) => {
    if (sel === 'meta[name="ae-private"][content="1"]') return isPrivateMeta ? {} : null;
    if (sel === ".overview-top") return getEl("overviewTop");
    return null;
  },
  querySelectorAll: () => [],
  addEventListener: () => {},
  execCommand: () => false,
};

const sandbox = {
  console,
  document: doc,
  window: null,
  location: { protocol, port: protocol === "file:" ? "" : "9233", origin: protocol === "file:" ? "null" : "http://127.0.0.1:9233", hash: "", reload: () => {} },
  navigator: { languages: ["zh-CN"], language: "zh-CN", platform: "MacIntel", userAgent: "Mac", clipboard: { writeText: async () => {} } },
  localStorage: makeSpyStorage("localStorage"),
  sessionStorage: makeSpyStorage("sessionStorage"),
  crypto: { getRandomValues: (arr) => { for (let k = 0; k < arr.length; k++) arr[k] = (k + 1) & 255; return arr; } },
  fetch: async () => { throw new Error("offline-in-unit-test"); },
  AbortController,
  URL,
  setTimeout: () => 1,
  clearTimeout: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  requestAnimationFrame: () => 1,
  innerWidth: 1280,
  innerHeight: 800,
  addEventListener: (type, fn) => {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  },
  removeEventListener: () => {},
  confirm: () => false,
  prompt: () => null,
  alert: () => {},
  getSelection: () => ({ rangeCount: 0, toString: () => "" }),
  ResizeObserver: class { observe() {} disconnect() {} },
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
const ctx = vm.createContext(sandbox);
vm.runInContext(scriptMatch[1], ctx);

console.log(JSON.stringify({
  title: doc.title,
  lang: doc.documentElement.lang,
  bodyText: body.textContent,
  storageTouches,
}));
"""
        runner = self.root / "frontend_check.cjs"
        runner.write_text(harness, encoding="utf-8")

        # 1. file:// 中文隐私对照页：只显示「请通过本机服务打开」，不展示报告/讲稿/审阅名，零 Storage 访问
        zh_file = subprocess.run(
            ["node", str(runner), str(zh_dir / "index.html"), "file:"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(zh_file.returncode, 0, zh_file.stdout + zh_file.stderr)
        zh_file_out = json.loads(zh_file.stdout)
        self.assertEqual(zh_file_out["title"], "隐私审阅")
        self.assertIn("请通过本机服务打开", zh_file_out["bodyText"])
        for secret in (
            self.SECRET_NAME,
            "Synthetic private paragraph body",
            "Secret speaker talking point",
            "Secret intro line",
        ):
            self.assertNotIn(secret, zh_file_out["bodyText"])
        self.assertEqual(zh_file_out["storageTouches"], [])

        # 2. file:// 英文隐私对照页
        en_file = subprocess.run(
            ["node", str(runner), str(en_dir / "index.html"), "file:"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(en_file.returncode, 0, en_file.stdout + en_file.stderr)
        en_file_out = json.loads(en_file.stdout)
        self.assertEqual(en_file_out["title"], "Private review")
        self.assertIn("Please open through the local service", en_file_out["bodyText"])
        self.assertNotIn("Synthetic private paragraph body", en_file_out["bodyText"])
        self.assertEqual(en_file_out["storageTouches"], [])


if __name__ == "__main__":
    unittest.main()
