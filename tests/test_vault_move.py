"""通过 CLI 与总览首页验证审阅移进、移出保险箱（#238）。所有审阅与材料都是合成数据。"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

import host_isolation
from tests.test_vault_overview import AE, SCRIPTS, _VaultServiceTestCase
from tests.test_video_review import synthetic_mp4

host_isolation.require_for_module(__name__)

sys.path.insert(0, str(AE.parent / "fixtures" / "docx"))

import make_word_native  # noqa: E402

# 真实加密卷根目录里由 macOS 维护的内容
VOLUME_FILES = (".fseventsd", ".metadata_never_index", ".Spotlight-V100", ".Trashes")

# 在独立子进程里先执行一段准备代码（给指定函数换上会失败或延迟的替身），再执行移动。生产代码不含测试开关。
DRIVER = """
import errno, json, os, shutil, signal, sys, threading, time
from pathlib import Path
sys.path[:0] = [{scripts!r}, {repo!r}]
import ae, build_viewer, ledger, review_stop, serve, vault, vault_move, vault_reviews

command, rid, target = sys.argv[1:4]
target = Path(target)

def failing_after(call, count, error=None):
    seen = []
    def wrapper(*args, **kwargs):
        seen.append(1)
        if len(seen) >= count:
            raise error or OSError("synthetic failure")
        return call(*args, **kwargs)
    return wrapper

def once(module, name, replacement):
    # 只有第一次调用走替身：回滚还要用原来的实现
    original = getattr(module, name)
    def wrapper(*args, **kwargs):
        setattr(module, name, original)
        return replacement(original, *args, **kwargs)
    setattr(module, name, wrapper)

def raising(error):
    def replacement(*_args, **_kwargs):
        raise error
    return replacement

{prelude}

result = {{"code": None}}
try:
    moved = vault_move.move_in(rid) if command == "move-in" else vault_move.move_out(rid, target)
    result.update(
        directory=str(moved.directory),
        leftovers=list(map(str, moved.leftovers)),
        changed=list(map(str, moved.changed)),
    )
except vault.VaultError as exc:
    result["code"] = exc.code
except KeyboardInterrupt:
    result["code"] = "interrupted"
{epilogue}
print(json.dumps(result))
"""

# 转登记之前各阶段的失败：准备代码，和对外的固定原因
FAULTS = {
    "copy": ("vault_move._copy_file = failing_after(vault_move._copy_file, 4)", "move-failed"),
    "full": (
        "vault_move._copy_file = failing_after(vault_move._copy_file, 4, OSError(errno.ENOSPC, 'synthetic'))",
        "move-no-space",
    ),
    "verify": (
        """
copy = vault_move._copy_file
def corrupt(source, target):
    result = copy(source, target)
    if source.name == "notes.json":
        data = bytearray(target.read_bytes())
        data[-2] ^= 1
        target.write_bytes(data)
    return result
vault_move._copy_file = corrupt
""",
        "move-verify-failed",
    ),
    "source-changed": (
        """
copy = vault_move._copy_file
def edit(source, target):
    result = copy(source, target)
    if source.name == "index.html":
        (source.parent / "late-synthetic-file.txt").write_text("late", encoding="utf-8")
    return result
vault_move._copy_file = edit
""",
        "move-source-changed",
    ),
    "rewrite": ("once(vault_move, '_rewrite', raising(OSError('synthetic')))", "move-failed"),
    "modes": (
        "once(vault_move._Transfer, 'restore_folder_modes', raising(PermissionError('synthetic')))",
        "move-failed",
    ),
    "register": ("once(ledger, 'assign_port', raising(OSError('synthetic')))", "move-failed"),
    "forget": ("once(ledger, 'forget', raising(OSError('synthetic')))", "move-failed"),
    "interrupt": ("once(ledger, 'forget', raising(KeyboardInterrupt()))", "interrupted"),
    "interrupt-after-forget": (
        """
def forget_then_interrupt(original, *args, **kwargs):
    original(*args, **kwargs)
    raise KeyboardInterrupt
once(ledger, "forget", forget_then_interrupt)
""",
        "interrupted",
    ),
}


def snapshot(directory: Path) -> dict[str, str]:
    """目录里每个文件的哈希。锁文件不算审阅数据：移动会先取锁。"""
    return {
        path.relative_to(directory).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith(".lock")
    }


@unittest.skipUnless(os.name == "posix", "fake 保险箱测试使用 POSIX 终端")
class VaultMoveTests(_VaultServiceTestCase):
    NAME = "Synthetic Moving Brief"
    SESSION = ("--harness", "synthetic", "--session", "sess-move")

    def setUp(self):
        super().setUp()
        self.create_vault(self.PASSWORD)
        self.unlock()
        self.reviews = self.root / "workspace"
        self.reviews.mkdir()

    def make_rich_report(self):
        """带样式表、图片、核验记录的报告，其中一处样式表用绝对路径引用。"""
        source = self.make_report()
        artwork = source.parent / "art"
        artwork.mkdir(exist_ok=True)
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
        (source.parent / "report-record.json").write_text('{"synthetic": true}', encoding="utf-8")
        script = source.parent / "script.md"
        script.write_text("# Synthetic script\n\n### 第 1 页｜First page\n\nSynthetic line\n", encoding="utf-8")
        return source, script

    def build_review(self, directory, *args):
        source, script = self.make_rich_report()
        built = self.build(source, directory, "--name", self.NAME, "--script", script, *args)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        return source, script, self.manifest(directory)["reviewId"]

    @staticmethod
    def manifest(directory):
        return json.loads((directory / "review.json").read_text(encoding="utf-8"))

    def ledger_entry(self, rid, *, private):
        path = (self.mount if private else self.home) / "reviews.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))["reviews"].get(rid)

    def vault_ports(self):
        first, last = json.loads((self.home / "reviews.json").read_text(encoding="utf-8"))["vault"]["portRange"]
        return range(first, last + 1)

    def annotate(self, rid):
        """通过真实服务留下批注、批次、分析轮次和处理记录，最后停止审阅。"""
        bound = self.cli("wakeup.py", "bind", rid, "--adapter", "wait", *self.SESSION)
        self.assertEqual(bound.returncode, 0, bound.stdout + bound.stderr)
        process, port = self.start_server(rid)
        status, health = self.request(port, "GET", "/api/health")
        self.assertEqual(status, 200, health)
        receiver = health["receiver"]["bindingId"]
        status, created = self.request(port, "POST", "/api/notes", {"page": 1, "text": "Synthetic edit"}, rid)
        self.assertEqual(status, 201, created)
        status, submitted = self.request(
            port, "POST", "/api/handoff", {"message": "Synthetic handoff", "receiverBindingId": receiver}, rid
        )
        self.assertEqual(status, 200, submitted)
        for command in (
            ("claim", rid),
            ("resolve", rid, created["note"]["id"], "--note", "Synthetic response"),
            ("done", rid, "--seq", "1", "--summary", "Synthetic summary"),
        ):
            done = self.cli("notes.py", *command, *self.SESSION)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        status, second = self.request(port, "POST", "/api/notes", {"page": 1, "text": "Synthetic pending"}, rid)
        self.assertEqual(status, 201, second)
        status, analysis = self.request(
            port,
            "POST",
            "/api/analysis/start",
            {"focus": "Synthetic focus", "page": 1, "receiverBindingId": receiver},
            rid,
        )
        self.assertEqual(status, 200, analysis)
        self.stop_review(rid)
        process.wait(timeout=10)
        return port, receiver

    def stop_review(self, rid):
        stopped = self.cli("serve.py", "stop", rid)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)

    def records(self, rid):
        """CLI 能读到的批注、批次和分析，去掉随目录变化的路径字段。"""
        shown = self.cli("notes.py", "show", rid, "--json", "--all")
        self.assertEqual(shown.returncode, 0, shown.stdout + shown.stderr)
        batches = self.cli("notes.py", "batches", rid)
        self.assertEqual(batches.returncode, 0, batches.stdout + batches.stderr)
        analysis = self.cli("notes.py", "analysis", rid, "--json")
        self.assertEqual(analysis.returncode, 0, analysis.stdout + analysis.stderr)
        receiver = self.cli("wakeup.py", "status", rid)
        self.assertEqual(receiver.returncode, 0, receiver.stdout + receiver.stderr)
        return {
            "notes": json.loads(shown.stdout)["notes"],
            "batches": batches.stdout,
            "analysis": json.loads(analysis.stdout),
            "receiver": json.loads(receiver.stdout),
        }

    def assert_same_files(self, before, directory):
        """除四个要改写路径或页面标记的文件外，其余逐字节相同。"""
        after = snapshot(directory)
        rewritten = {"review.json", "index.html", ".agent-binding.json"}
        for name in before.keys() - rewritten:
            self.assertEqual(after.get(name), before[name], name)
        self.assertEqual(rewritten - after.keys(), set())

    def move_out(self, rid, target, *answers):
        return self.terminal_ae(
            "vault",
            "move-out",
            rid,
            "--to",
            str(target),
            answers=answers or (("输入 yes 继续", "yes"), ("前 8 位", rid[:8])),
        )

    def test_move_in_then_out_keeps_identity_records_and_working_review(self):
        outside = self.reviews / "moving-review"
        source, script, rid = self.build_review(outside)
        old_port, receiver = self.annotate(rid)
        records, files = self.records(rid), snapshot(outside)
        self.assertEqual(records["notes"][0]["status"], "resolved")
        self.assertIn("Synthetic focus", json.dumps(records["analysis"]))

        moved = self.run_ae("vault", "move-in", rid)

        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)
        self.assertFalse(outside.exists())
        for original in (source, script, source.parent / "art" / "pixel.svg"):
            self.assertTrue(original.is_file(), "卷外原件只提示，不删除")
            self.assertIn(str(original), moved.stdout)
        self.assertIn("可以删除", moved.stdout)
        self.assertIn(f"http://127.0.0.1:{old_port}/", moved.stdout)
        self.assertIn("站点数据", moved.stdout)
        entry = self.ledger_entry(rid, private=True)
        inside = Path(entry["dir"])
        self.assertTrue(inside.is_relative_to(self.mount))
        self.assertIn(entry["port"], self.vault_ports())
        self.assert_no_external_trace(rid, str(outside), outside.name, self.NAME)
        self.assertEqual(self.records(rid), records)
        self.assert_same_files(files, inside)
        manifest = self.manifest(inside)
        self.assertEqual(manifest["reviewId"], rid)
        self.assertEqual(manifest["reviewDir"], str(inside))
        for kind, original in (("report", source), ("script", script)):
            recorded = (inside / manifest["sources"][kind]).resolve()
            self.assertEqual(str(recorded), manifest["sourcesAbs"][kind])
            self.assertTrue(recorded.is_relative_to(self.mount / "materials"))
            self.assertEqual(recorded.read_bytes(), original.read_bytes())
        self.assertTrue((recorded.parents[1] / "report" / "report-record.json").is_file())
        page = (inside / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="ae-private"', page)
        self.assertNotIn(f"<title>{manifest['title']}</title>", page)

        # 卷外原件删掉后，隐私审阅仍能重建、启动和批注
        shutil.rmtree(source.parent)
        rebuilt = self.cli("build_viewer.py", "--rebuild", inside)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
        page = (inside / "index.html").read_text(encoding="utf-8")
        self.assertIn("rgb(1, 2, 3)", page)
        self.assertIn("data:image/svg+xml;base64,", page)
        process, port = self.start_server(rid)
        self.assertEqual(port, entry["port"])
        status, health = self.request(port, "GET", "/api/health")
        self.assertEqual(health["receiver"]["bindingId"], receiver)
        self.stop_review(rid)
        process.wait(timeout=10)
        records, files = self.records(rid), snapshot(inside)

        # 移出：两次确认后回到审阅台账，卷内副本删除
        target = self.reviews / "handed over"
        code, output = self.move_out(rid, target)

        self.assertEqual(code, 0, output)
        self.assertIn("明文", output)
        self.assertFalse(inside.exists())
        self.assertEqual(list((self.mount / "materials").iterdir()), [])
        self.assertIsNone(self.ledger_entry(rid, private=True))
        entry = self.ledger_entry(rid, private=False)
        self.assertEqual(entry["dir"], str(target))
        self.assertNotIn(entry["port"], self.vault_ports())
        self.assertEqual(self.records(rid), records)
        self.assert_same_files(files, target)
        manifest = self.manifest(target)
        report = (target / manifest["sources"]["report"]).resolve()
        self.assertEqual(str(report), manifest["sourcesAbs"]["report"])
        self.assertTrue(report.is_relative_to(target / "materials"))
        page = (target / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('<meta name="ae-private"', page)
        self.assertIn(f"<title>{manifest['title']}</title>", page)
        self.assertNotIn(str(self.mount), (target / "review.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.mount), (target / ".agent-binding.json").read_text(encoding="utf-8"))

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        rebuilt = self.cli("build_viewer.py", "--rebuild", target)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
        _process, port = self.start_server(rid)
        self.assertEqual(port, entry["port"])
        status, created = self.request(port, "POST", "/api/notes", {"page": 1, "text": "Synthetic after"}, rid)
        self.assertEqual(status, 201, created)

    def test_external_slide_pdf_moves_with_deck_and_survives_rebuilds(self):
        from fixtures.pptx import make_pptx
        from fixtures.pptx.fake_tools import blank_pdf, solid_png, write_python_tool

        tools = self.root / "bin"
        tools.mkdir()
        write_python_tool(
            tools,
            "pdftoppm",
            "import sys\nfrom pathlib import Path\n"
            f"for n in (1, 2): Path(f'{{sys.argv[-1]}}-{{n}}.png').write_bytes({solid_png()!r})\n",
        )
        self.env["PATH"] = f"{tools}{os.pathsep}{os.defpath}"
        source = make_pptx.build_sample(self.root / "inputs" / "deck.pptx")
        pdf = self.root / "elsewhere.pdf"
        pdf.write_bytes(blank_pdf())
        outside = self.reviews / "slide-review"
        built = self.build(source, outside, "--pptx-pdf", pdf)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        rid = self.manifest(outside)["reviewId"]
        moved = self.run_ae("vault", "move-in", rid)
        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)
        inside = Path(self.ledger_entry(rid, private=True)["dir"])
        self.assertTrue(Path(self.manifest(inside)["sourcesAbs"]["pptxPdf"]).is_relative_to(self.mount / "materials"))
        pdf.unlink()
        rebuilt = self.cli("build_viewer.py", "--rebuild", inside)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
        target = self.reviews / "slide-out"
        code, output = self.move_out(rid, target)
        self.assertEqual(code, 0, output)
        exported = (target / self.manifest(target)["sources"]["pptxPdf"]).resolve()
        self.assertTrue(exported.is_relative_to(target))
        self.assertEqual(exported.read_bytes(), blank_pdf())
        rebuilt = self.cli("build_viewer.py", "--rebuild", target)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)

    def test_video_review_moves_with_its_private_cut_even_without_the_original(self):
        original = self.root / "inputs" / "cut.mp4"
        original.parent.mkdir()
        original.write_bytes(synthetic_mp4(frames=60, fps=30, width=320, height=180))
        outside = self.reviews / "video-review"
        built = self.build(original, outside, "--name", self.NAME)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        rid = self.manifest(outside)["reviewId"]
        cut = (outside / "media" / "v1.mp4").read_bytes()
        original.unlink()
        # 源工程渲染凭据记着成片哈希：移进后删掉能认出这份成片的那一条，其余保留
        renders = self.home / "video-renders"
        renders.mkdir(mode=0o700)
        for name, digest in (("a" * 64, hashlib.sha256(cut).hexdigest()), ("b" * 64, "0" * 64)):
            record = renders / f"{name}.json"
            record.write_text(json.dumps({"root": "/synthetic", "sha256": digest}), encoding="utf-8")
            record.chmod(0o600)

        moved = self.run_ae("vault", "move-in", str(outside))

        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)
        inside = Path(self.ledger_entry(rid, private=True)["dir"])
        self.assertEqual((inside / "media" / "v1.mp4").read_bytes(), cut)
        self.assertEqual([path.name for path in renders.iterdir()], ["b" * 64 + ".json"])
        rebuilt = self.cli("build_viewer.py", "--rebuild", inside)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
        target = self.reviews / "video-out"
        code, output = self.move_out(rid, target)
        self.assertEqual(code, 0, output)
        self.assertEqual((target / "media" / "v1.mp4").read_bytes(), cut)
        rebuilt = self.cli("build_viewer.py", "--rebuild", target)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)

    def test_shared_material_stays_for_the_other_private_review(self):
        first, second = self.mount / "shared-first", self.mount / "shared-second"
        _source, _script, rid = self.build_review(first)
        report = Path(self.manifest(first)["sourcesAbs"]["report"])
        built = self.build(report, second, "--name", "Synthetic second")
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        self.assertEqual(self.manifest(second)["sourcesAbs"]["report"], str(report))

        code, output = self.move_out(rid, self.reviews / "shared-out")

        self.assertEqual(code, 0, output)
        self.assertFalse(first.exists())
        self.assertTrue(report.is_file())
        self.assertIn("仍在保险箱内", output)
        for directory in (second, self.reviews / "shared-out"):
            rebuilt = self.cli("build_viewer.py", "--rebuild", directory)
            self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)

    def test_move_out_does_not_own_a_user_project_in_the_materials_area(self):
        project = self.mount / "materials" / "review-01234567"
        (project / "report").mkdir(parents=True)
        report = Path(shutil.copy(self.make_report(), project / "report" / "first.html"))
        (project / "report" / "other.txt").write_text("Synthetic unrelated material", encoding="utf-8")
        (project / ".material-copies.json").write_text('{"version": 1}', encoding="utf-8")
        inside, target = self.mount / "from-project", self.reviews / "out-of-project"
        built = self.build(report, inside, "--name", self.NAME)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        before = snapshot(project)

        moved = self.drive("", "move-out", self.manifest(inside)["reviewId"], target)

        self.assertIsNone(moved["code"])
        self.assertEqual(moved["leftovers"], [str(project)])
        self.assertEqual(snapshot(project), before)
        self.assertEqual(snapshot(target / "materials"), {"report/first.html": before["report/first.html"]})

    def test_move_out_never_exports_unreferenced_additions_to_a_managed_copy(self):
        inside, target = self.mount / "extra-materials", self.reviews / "extra-out"
        _source, _script, rid = self.build_review(inside)
        report = Path(self.manifest(inside)["sourcesAbs"]["report"])
        project = report.parents[1]
        (report.parent / "other.txt").write_text("Synthetic other project", encoding="utf-8")
        (project / "unrelated" / ".git").mkdir(parents=True)
        (project / "unrelated" / ".git" / "HEAD").write_text("Synthetic history", encoding="utf-8")
        before = snapshot(project)

        moved = self.drive("", "move-out", rid, target)

        self.assertIsNone(moved["code"])
        self.assertEqual(moved["leftovers"], [str(project)])
        self.assertEqual(snapshot(project), before)
        excluded = {"report/other.txt", "unrelated/.git/HEAD", ".material-copies.json"}
        self.assertEqual(snapshot(target / "materials"), {k: v for k, v in before.items() if k not in excluded})

    def test_replaced_review_root_or_parent_cannot_move_another_directory(self):
        for part in ("root", "parent"):
            with self.subTest(part=part):
                outside = self.reviews / part / "review"
                _, _, rid = self.build_review(outside)
                registered = self.ledger_entry(rid, private=False)
                original = outside if part == "root" else outside.parent
                target = self.reviews / ("relocated-" + part)
                original.rename(target)
                original.symlink_to(target, target_is_directory=True)
                (target / "unrelated.txt").write_text("synthetic", encoding="utf-8")
                before = snapshot(target)
                self.assert_refused("符号链接", "move-in", rid)
                self.assertTrue(original.is_symlink())
                self.assertEqual(snapshot(target), before)
                self.assertEqual(self.ledger_entry(rid, private=False), registered)
                self.assertIsNone(self.ledger_entry(rid, private=True))

    def test_legacy_viewer_must_be_rebuilt_before_moving_or_serving(self):
        outside = self.reviews / "legacy-viewer"
        _, _, rid = self.build_review(outside)
        legacy = "<html><head><title>Legacy</title></head><body>synthetic-secret</body></html>"
        (outside / "index.html").write_text(legacy, encoding="utf-8")
        refused = self.run_ae("vault", "move-in", rid)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--rebuild", refused.stderr)
        self.assertIsNone(self.ledger_entry(rid, private=True))
        self.assertEqual((outside / "index.html").read_text(encoding="utf-8"), legacy)
        rebuilt = self.cli("build_viewer.py", "--rebuild", outside)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr)
        moved = self.run_ae("vault", "move-in", rid)
        self.assertEqual(moved.returncode, 0, moved.stderr)
        inside = Path(self.ledger_entry(rid, private=True)["dir"])
        (inside / "index.html").write_text(legacy, encoding="utf-8")
        process, port = self.start_server(rid)
        try:
            status, _, body = self.raw_request(port, "GET", "/")
            self.assertEqual(status, 409)
            self.assertNotIn(b"synthetic-secret", body)
        finally:
            self.stop_server(process)

    def test_review_recorded_in_the_first_manifest_format_moves(self):
        """0.1 版把绝对路径记在 sources、相对路径记在 sourcesRel，移动后仍按这个格式改写。"""
        outside = self.reviews / "old-format"
        _source, _script, rid = self.build_review(outside)
        manifest = self.manifest(outside)
        manifest["sourcesRel"], manifest["sources"] = manifest["sources"], manifest.pop("sourcesAbs")
        (outside / "review.json").write_text(json.dumps(manifest), encoding="utf-8")

        moved = self.run_ae("vault", "move-in", rid)

        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)
        inside = Path(self.ledger_entry(rid, private=True)["dir"])
        manifest = self.manifest(inside)
        self.assertNotIn("sourcesAbs", manifest)
        self.assertEqual(str((inside / manifest["sourcesRel"]["report"]).resolve()), manifest["sources"]["report"])
        self.assertTrue(Path(manifest["sources"]["report"]).is_relative_to(self.mount / "materials"))
        rebuilt = self.cli("build_viewer.py", "--rebuild", inside)
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)

    def drive(self, prelude, command, rid, target="", *, epilogue="", expect=0):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                DRIVER.format(scripts=str(SCRIPTS), repo=str(AE.parent), prelude=prelude, epilogue=epilogue),
                command,
                rid,
                str(target),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        return json.loads(result.stdout.splitlines()[-1]) if expect == 0 else None

    def test_failed_move_in_restores_the_review_and_both_ledgers(self):
        outside = self.reviews / "rollback-in"
        _source, _script, rid = self.build_review(outside)
        self.annotate(rid)
        files = snapshot(outside)
        ordinary = (self.home / "reviews.json").read_bytes()
        for fault, (prelude, code) in FAULTS.items():
            with self.subTest(fault=fault):
                self.assertEqual(self.drive(prelude, "move-in", rid)["code"], code)
                (outside / "late-synthetic-file.txt").unlink(missing_ok=True)
                self.assertEqual(snapshot(outside), files)
                self.assertEqual((self.home / "reviews.json").read_bytes(), ordinary)
                self.assertIsNone(self.ledger_entry(rid, private=True))
                leftovers = [
                    path
                    for path in self.mount.rglob("*")
                    if path.is_file()
                    and path.relative_to(self.mount).parts[0] not in (*VOLUME_FILES, "reviews.json", ".reviews.lock")
                ]
                self.assertEqual(leftovers, [])
        moved = self.run_ae("vault", "move-in", rid)
        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)

    def test_failed_move_out_leaves_no_plaintext_and_keeps_the_private_review(self):
        inside = self.mount / "rollback-out"
        _source, _script, rid = self.build_review(inside)
        self.annotate(rid)
        ordinary = (self.home / "reviews.json").read_bytes()
        private = (self.mount / "reviews.json").read_bytes()
        existing = self.reviews / "empty-target"
        existing.mkdir()
        for target in (self.reviews / "new-target", existing):
            for fault, (prelude, code) in FAULTS.items():
                with self.subTest(fault=fault, target=target.name):
                    files = snapshot(self.mount)
                    self.assertEqual(self.drive(prelude, "move-out", rid, target)["code"], code)
                    (inside / "late-synthetic-file.txt").unlink(missing_ok=True)
                    self.assertEqual(snapshot(self.mount), files)
                    self.assertEqual((self.home / "reviews.json").read_bytes(), ordinary)
                    self.assertEqual((self.mount / "reviews.json").read_bytes(), private)
                    self.assertEqual(target.exists(), target is existing)
                    if target is existing:
                        self.assertEqual(list(target.iterdir()), [])

    def test_failed_move_out_keeps_files_that_others_put_in_the_target(self):
        """回滚只撤销这次写入的内容：目标目录里别人的文件、后来出现的目录和链接都不能动。"""
        inside = self.mount / "foreign-out"
        _source, _script, rid = self.build_review(inside)
        files = snapshot(self.mount)
        existing = self.reviews / "existing-target"
        existing.mkdir()
        dropped = """
copy, seen = vault_move._copy_file, []
def interfering(source, place):
    seen.append(1)
    if len(seen) == 2:
        (target / "foreign.txt").write_text("foreign", encoding="utf-8")
    if len(seen) == 3:
        raise OSError("synthetic failure")
    return copy(source, place)
vault_move._copy_file = interfering
"""
        for target in (existing, self.reviews / "fresh-target"):
            with self.subTest(target=target.name):
                self.assertEqual(self.drive(dropped, "move-out", rid, target)["code"], "move-failed")
                self.assertEqual(snapshot(target), {"foreign.txt": hashlib.sha256(b"foreign").hexdigest()})
        appearing = """
plan = vault_move._plan
def late(*args, **kwargs):
    {appear}
    return plan(*args, **kwargs)
vault_move._plan = late
"""
        foreign = self.reviews / "foreign-directory"
        foreign.mkdir()
        (foreign / "review.json").write_text("foreign", encoding="utf-8")
        before = snapshot(foreign)
        for name, appear in (
            ("late-directory", f"shutil.copytree({str(foreign)!r}, target)"),
            ("late-link", f"target.symlink_to({str(foreign)!r})"),
        ):
            with self.subTest(target=name):
                target = self.reviews / name
                code = self.drive(appearing.format(appear=appear), "move-out", rid, target)["code"]
                self.assertEqual(code, "move-failed")
                self.assertEqual(snapshot(target), before)
                self.assertEqual(snapshot(foreign), before)
        self.assertEqual(snapshot(self.mount), files)

    def test_target_is_checked_again_after_waiting_for_the_locks(self):
        inside = self.mount / "recheck-out"
        _source, _script, rid = self.build_review(inside)
        target = self.reviews / "recheck-target"
        prelude = """
def appear(original, review):
    target.mkdir()
    (target / "keep.txt").write_text("foreign", encoding="utf-8")
    return original(review)
once(vault_move, "_assert_stopped", appear)
"""
        self.assertEqual(self.drive(prelude, "move-out", rid, target)["code"], "move-target-invalid")
        self.assertEqual([path.name for path in target.iterdir()], ["keep.txt"])

    def test_rollback_preserves_a_replaced_target_file_and_reports_it(self):
        inside, target = self.mount / "replaced-file", self.reviews / "replaced-out"
        _source, _script, rid = self.build_review(inside)
        before = snapshot(inside)
        prelude = """
def replace(original, *args, **kwargs):
    other = target / "foreign.txt"
    other.write_text("Synthetic foreign", encoding="utf-8")
    other.replace(target / "review.json")
    raise OSError("synthetic failure")
once(vault_move, "_reregister", replace)
"""
        self.assertEqual(self.drive(prelude, "move-out", rid, target)["code"], "move-rollback-failed")
        self.assertEqual(snapshot(target), {"review.json": hashlib.sha256(b"Synthetic foreign").hexdigest()})
        self.assertEqual(snapshot(inside), before)
        self.assert_status_mentions(target)

    def test_registration_cannot_replace_or_forget_another_entry_with_the_same_id(self):
        inside, target = self.mount / "competing", self.reviews / "competing-out"
        _source, _script, rid = self.build_review(inside)
        before = snapshot(inside)
        prelude = """
def competing(original, *args, **kwargs):
    ledger.register(rid, target.with_name("competing-registration"), root=kwargs["root"])
    return original(*args, **kwargs)
once(ledger, "assign_port", competing)
"""
        self.assertEqual(self.drive(prelude, "move-out", rid, target)["code"], "move-conflict")
        self.assertEqual(self.ledger_entry(rid, private=False)["dir"], str(target.with_name("competing-registration")))
        self.assertEqual(self.ledger_entry(rid, private=True)["dir"], str(inside))
        self.assertEqual(snapshot(inside), before)
        self.assertFalse(target.exists())

    def test_forget_checks_expected_source_under_the_ledger_lock(self):
        outside = self.reviews / "source-race"
        _source, _script, rid = self.build_review(outside)
        before = snapshot(outside)
        competing = self.reviews / "replacement"
        prelude = """
def changed(original, *args, **kwargs):
    original(rid)
    ledger.register(rid, target)
    return original(*args, **kwargs)
once(ledger, "forget", changed)
"""
        self.assertEqual(self.drive(prelude, "move-in", rid, competing)["code"], "move-failed")
        self.assertEqual(self.ledger_entry(rid, private=False)["dir"], str(competing))
        self.assertIsNone(self.ledger_entry(rid, private=True))
        self.assertEqual(snapshot(outside), before)

    def test_directories_that_other_reviews_use_are_not_moved(self):
        """另一份审阅的目录、材料或资源根在审阅目录里时，两个方向都拒绝，否则会一起搬走并删除。"""
        for where, command in ((self.reviews, ("move-in",)), (self.mount, ("move-out",))):
            with self.subTest(command=command):
                outer = where / "outer-review"
                source, _script, rid = self.build_review(outer)
                arguments = (*command, rid, *(("--to", str(self.reviews / "x")) if where == self.mount else ()))
                nested = outer / "nested-review"
                built = self.build(source, nested, "--name", "Synthetic nested")
                self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
                files = snapshot(where)
                self.assert_refused("其他审阅", *arguments)
                self.assertEqual(snapshot(where), files)
                shutil.rmtree(nested)

                # 另一份审阅的材料放在这个目录里
                (outer / "material").mkdir()
                report = Path(shutil.copy(self.make_report(), outer / "material" / "report.html"))
                neighbour = where / "neighbour-review"
                built = self.build(report, neighbour, "--name", "Synthetic neighbour")
                self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
                self.assertEqual(self.manifest(neighbour)["sourcesAbs"]["report"], str(report))
                self.assert_refused("其他审阅", *arguments)
                self.assertTrue(report.is_file())
                self.assertFalse((self.reviews / "x").exists())
                shutil.rmtree(neighbour)

    def test_updates_made_while_waiting_for_the_locks_are_kept(self):
        for where, command in ((self.reviews, "move-in"), (self.mount, "move-out")):
            with self.subTest(command=command):
                directory = where / f"late-update-{command}"
                _source, _script, rid = self.build_review(directory)
                prelude = """
def update(original, directory, **kwargs):
    path = Path(directory) / "review.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**manifest, "syntheticUpdate": "late"}), encoding="utf-8")
    return original(directory, **kwargs)
once(review_stop, "operation", update)
"""
                moved = self.drive(prelude, command, rid, self.reviews / "late-update-target")
                self.assertIsNone(moved["code"])
                self.assertEqual(self.manifest(Path(moved["directory"]))["syntheticUpdate"], "late")

    def test_another_reports_embedded_image_keeps_the_source_directory_in_place(self):
        directory = self.reviews / "image-owner"
        _source, _script, rid = self.build_review(directory)
        artwork = directory / "shared.svg"
        artwork.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>', encoding="utf-8")
        neighbour = self.reviews / "other.html"
        neighbour.write_text(
            '<title>Other</title><section class="page" data-page="1"><img src="image-owner/shared.svg"></section>',
            encoding="utf-8",
        )
        built = self.build(neighbour, self.reviews / "other-review", "--name", "Synthetic neighbour")
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        self.assert_refused("其他审阅", "move-in", rid)
        self.assertTrue(artwork.exists())

    LATE_WRITE = """
def write(original, review, *args, **kwargs):
    port = original(review, *args, **kwargs)
    (review.directory / "sections").mkdir(exist_ok=True)
    (review.directory / "sections" / "new.txt").write_text("new", encoding="utf-8")
    (review.directory / ".foreign.lock").touch()
    (review.directory / ".annotation-wait.other").write_text("other", encoding="utf-8")
    with (review.directory / "notes.json").open("a", encoding="utf-8") as handle:
        handle.write(" ")
    return port
once(vault_move, "_reregister", write)
"""

    def test_files_changed_after_the_last_check_are_kept_and_reported(self):
        for where, command in ((self.reviews, "move-in"), (self.mount, "move-out")):
            with self.subTest(command=command):
                directory = where / f"late-write-{command}"
                _source, _script, rid = self.build_review(directory)
                (directory / "notes.json").write_text('{"version": 1, "notes": []}', encoding="utf-8")

                moved = self.drive(self.LATE_WRITE, command, rid, self.reviews / "late-write-target")

                kept = {
                    directory / "notes.json",
                    directory / "sections" / "new.txt",
                    directory / ".foreign.lock",
                    directory / ".annotation-wait.other",
                }
                self.assertIsNone(moved["code"])
                self.assertEqual(set(map(Path, moved["changed"])), kept)
                self.assertEqual({path for path in directory.rglob("*") if path.is_file()}, kept)
                self.assertEqual(moved["leftovers"], [])
                self.assertFalse((Path(moved["directory"]) / "sections").exists())

    def test_cli_lists_files_kept_because_they_changed(self):
        directory = self.reviews / "late-write-cli"
        _source, _script, rid = self.build_review(directory)
        (directory / "notes.json").write_text('{"version": 1, "notes": []}', encoding="utf-8")
        epilogue = """
raise SystemExit(0)
"""
        driver = DRIVER.format(
            scripts=str(SCRIPTS),
            repo=str(AE.parent),
            prelude=self.LATE_WRITE + '\nraise SystemExit(ae.main(["vault", command, rid]))',
            epilogue=epilogue,
        )
        shown = subprocess.run(
            [sys.executable, "-c", driver, "move-in", rid, ""], env=self.env, capture_output=True, text=True, timeout=30
        )
        self.assertEqual(shown.returncode, 0, shown.stdout + shown.stderr)
        self.assertIn("又有改动", shown.stderr)
        self.assertIn(str(directory / "sections" / "new.txt"), shown.stderr)
        self.assert_status_mentions(directory)
        shutil.rmtree(directory)
        self.assert_status_mentions(directory, shown=False)

    def assert_status_mentions(self, path, *, shown=True):
        """没清完的明文目录要在状态里提醒；机器可读输出只有状态，不含路径。"""
        status = self.run_ae("vault", "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        (self.assertIn if shown else self.assertNotIn)(str(path), status.stdout)
        self.assertNotIn(str(path), self.run_ae("vault", "status", "--json").stdout)

    def test_killed_move_out_is_reported_until_the_plaintext_is_removed(self):
        inside = self.mount / "killed-out"
        _source, _script, rid = self.build_review(inside)
        files = snapshot(inside)
        target = self.reviews / "killed-target"
        self.drive("once(vault_move, '_rewrite', lambda *_a, **_k: os._exit(9))", "move-out", rid, target, expect=9)
        self.assertTrue(any(target.iterdir()))
        self.assertEqual(snapshot(inside), files)
        self.assert_status_mentions(target)
        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        self.assert_status_mentions(target, shown=False)
        self.assert_no_external_trace(str(target))
        code, output = self.terminal_ae("vault", "unlock", answers=[("输入口令", self.PASSWORD)])
        self.assertEqual(code, 0, output)
        self.assertIn(target.name, output)
        shutil.rmtree(target)
        self.assert_status_mentions(target, shown=False)
        code, output = self.move_out(rid, target)
        self.assertEqual(code, 0, output)

    def test_retry_to_a_different_directory_keeps_warning_about_earlier_plaintext(self):
        inside = self.mount / "retried"
        _source, _script, rid = self.build_review(inside)
        target = self.reviews / "first-attempt"
        self.drive("once(vault_move, '_rewrite', lambda *_a, **_k: os._exit(9))", "move-out", rid, target, expect=9)
        moved = self.drive("", "move-out", rid, self.reviews / "second-attempt")
        self.assertIsNone(moved["code"])
        self.assert_status_mentions(target)
        shutil.rmtree(target)
        self.assert_status_mentions(target, shown=False)

    def test_interrupt_while_deleting_the_source_is_a_finished_move(self):
        directory = self.reviews / "interrupted-delete"
        _source, _script, rid = self.build_review(directory)
        moved = self.drive("once(vault_move._Transfer, 'retire', raising(KeyboardInterrupt()))", "move-in", rid)
        self.assertEqual((moved["code"], moved["leftovers"]), (None, [str(directory)]))
        self.assertIsNone(self.ledger_entry(rid, private=False))
        self.assertEqual(self.ledger_entry(rid, private=True)["dir"], moved["directory"])
        self.assert_status_mentions(directory)

    def test_rebuild_in_progress_does_not_bring_the_outside_copy_back(self):
        directory = self.reviews / "rebuild-race"
        _source, _script, rid = self.build_review(directory)
        outcome = self.drive(
            """
reached, release, parts, rebuilt = threading.Event(), threading.Event(), build_viewer.report_parts, []
def slow(*args, **kwargs):
    if threading.current_thread().name == "rebuild":
        reached.set()
        release.wait(10)
    return parts(*args, **kwargs)
build_viewer.report_parts = slow
origin = ledger.get(rid)["dir"]
def rebuild():
    try:
        rebuilt.append(build_viewer.main(["--rebuild", origin, "--no-scan-skills"]))
    except SystemExit as exc:
        rebuilt.append(str(exc))
thread = threading.Thread(target=rebuild, name="rebuild")
thread.start()
reached.wait(10)
""",
            "move-in",
            rid,
            epilogue="""
release.set()
thread.join(10)
result["rebuilt"] = rebuilt
result["registered"] = ledger.try_register(rid, Path(origin))
""",
        )
        self.assertIsNone(outcome["code"], outcome)
        self.assertEqual(len(outcome["rebuilt"]), 1)
        self.assertNotIn(outcome["rebuilt"][0], (0, None))
        self.assertIn("review.json", outcome["registered"])
        self.assertFalse(directory.exists())
        self.assertIsNone(self.ledger_entry(rid, private=False))

    def test_absolute_resources_of_a_report_inside_the_review_follow_the_move(self):
        source, _script = self.make_rich_report()
        directory = self.reviews / "self-contained"
        shutil.copytree(source.parent, directory / "material")
        report = directory / "material" / source.name
        report.write_text(
            report.read_text(encoding="utf-8").replace(str(source.parent), str(report.parent)), encoding="utf-8"
        )
        self.assertIn(str(directory), report.read_text(encoding="utf-8"))
        built = self.build(report, directory, "--name", self.NAME)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        shutil.rmtree(source.parent)
        rid = self.manifest(directory)["reviewId"]

        moved = self.run_ae("vault", "move-in", rid)
        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)
        inside = Path(self.ledger_entry(rid, private=True)["dir"])
        target = self.reviews / "self-contained-out"
        for place in (inside, target):
            with self.subTest(place=place.name):
                if place == target:
                    code, output = self.move_out(rid, target)
                    self.assertEqual(code, 0, output)
                rebuilt = self.cli("build_viewer.py", "--rebuild", place)
                self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
                self.assertIn("rgb(1, 2, 3)", (place / "index.html").read_text(encoding="utf-8"))

    def test_word_records_follow_the_document(self):
        """Word 的批次和修订记录按文档路径的哈希认文档，移动后要仍能认出来。"""
        document = make_word_native.build(self.root / "inputs" / "synthetic.docx", "MOVE-OK")
        directory = self.reviews / "word-review"
        built = self.build(document, directory, "--name", self.NAME)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        rid = self.manifest(directory)["reviewId"]

        def key(path):
            return hashlib.sha256(str(path).encode()).hexdigest()

        old = key(self.manifest(directory)["sourcesAbs"]["report"])
        (directory / "word-revisions.json").write_text(
            json.dumps({"document": old, "reviewId": rid, "operations": [{"plan": {"documentKey": old}}]}),
            encoding="utf-8",
        )
        (directory / "handoff.json").write_text(
            json.dumps({"items": [{"seq": 1, "status": "done", "wordSubmission": {"documentKey": old, "text": old}}]}),
            encoding="utf-8",
        )
        moved = self.run_ae("vault", "move-in", rid)
        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)
        code, output = self.move_out(rid, self.reviews / "word-out")
        self.assertEqual(code, 0, output)

        moved = self.reviews / "word-out"
        new = key(self.manifest(moved)["sourcesAbs"]["report"])
        self.assertNotEqual(new, old)
        journal = json.loads((moved / "word-revisions.json").read_text(encoding="utf-8"))
        self.assertEqual((journal["document"], journal["operations"][0]["plan"]["documentKey"]), (new, new))
        batch = json.loads((moved / "handoff.json").read_text(encoding="utf-8"))["items"][0]["wordSubmission"]
        self.assertEqual(batch, {"documentKey": new, "text": old}, "只改文档键，其余内容不动")

    def test_video_review_linked_to_a_source_project_stays_outside(self):
        original = self.root / "inputs" / "linked.mp4"
        original.parent.mkdir()
        original.write_bytes(synthetic_mp4(frames=60, fps=30, width=320, height=180))
        directory = self.reviews / "linked-video"
        built = self.build(original, directory, "--name", self.NAME)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        manifest = self.manifest(directory)
        manifest["video"]["sourceProject"] = {"root": "/synthetic-project"}
        (directory / "review.json").write_text(json.dumps(manifest), encoding="utf-8")
        files = snapshot(directory)
        self.assert_refused("源工程", "move-in", manifest["reviewId"])
        self.assertEqual(snapshot(directory), files)

    def test_stopping_the_overview_home_rolls_back_a_running_move(self):
        inside = self.mount / "stopped-home"
        _source, _script, rid = self.build_review(inside)
        files = snapshot(inside)
        target, marker = self.reviews / "stopped-target", self.root / "copying"
        driver = DRIVER.format(
            scripts=str(SCRIPTS),
            repo=str(AE.parent),
            prelude="""
copy = vault_move._copy_file
def slow(source, place):
    result = copy(source, place)
    target.touch()
    time.sleep(0.4)
    return result
vault_move._copy_file = slow
raise SystemExit(serve.main(["overview", "--no-open"]))
""",
            epilogue="",
        )
        process, port = self.wait_for_server(
            subprocess.Popen(
                [sys.executable, "-c", driver, "serve", rid, str(marker)],
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )
        )
        host = self.request(port, "GET", "/api/health")[1]["hostId"]
        body = {"reviewId": rid, "to": str(target)}
        status, first = self.request(port, "POST", "/api/vault/move-out", body, host_id=host)
        self.assertEqual(status, 200, first)

        def confirm():
            with contextlib.suppress(OSError, http.client.HTTPException, ValueError):
                self.request(port, "POST", "/api/vault/move-out", {**body, "token": first["token"]}, host_id=host)

        request = threading.Thread(target=confirm)
        request.start()
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(marker.exists())
        process.terminate()
        process.send_signal(signal.SIGINT)  # 等回滚时再按 Ctrl+C 也不能打断它
        process.wait(timeout=20)
        request.join(10)
        self.assertFalse(target.exists())
        self.assertEqual(snapshot(inside), files)
        self.assertEqual(self.ledger_entry(rid, private=True)["dir"], str(inside))
        self.assertIsNone(self.ledger_entry(rid, private=False))

    def test_target_inside_ae_home_is_refused_whatever_the_letter_case(self):
        inside = self.mount / "case-out"
        _source, _script, rid = self.build_review(inside)
        variant = self.home.with_name(self.home.name.swapcase())
        if not variant.exists():
            self.skipTest("文件系统区分大小写")
        self.assert_refused("目标目录", "move-out", rid, "--to", str(variant / "inside-home"))

    def test_move_out_needs_both_confirmations(self):
        inside = self.mount / "confirm-out"
        _source, _script, rid = self.build_review(inside)
        files, target = snapshot(self.mount), self.reviews / "confirm-target"
        for answers in (
            (("输入 yes 继续", "no"),),
            (("输入 yes 继续", "yes"), ("前 8 位", "yes")),
        ):
            with self.subTest(answers=answers):
                code, output = self.move_out(rid, target, *answers)
                self.assertEqual(code, 1, output)
                self.assertIn("已取消", output)
                self.assertFalse(target.exists())
                self.assertEqual(snapshot(self.mount), files)
        without_terminal = self.run_ae("vault", "move-out", rid, "--to", str(target), input_text="yes\n" + rid[:8])
        self.assertEqual(without_terminal.returncode, 1)
        self.assertIn("需要可交互的终端", without_terminal.stderr)
        self.assertFalse(target.exists())

    def assert_refused(self, message, *args):
        result = self.run_ae("vault", *args)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)

    def test_moves_are_refused_until_the_review_and_target_are_safe(self):
        outside, inside = self.reviews / "refused-in", self.mount / "refused-out"
        source, _script, rid = self.build_review(outside)
        shutil.rmtree(source.parent / "art")
        (source.parent / "report-record.json").unlink()
        _source, _script, private_rid = self.build_review(inside)
        target = self.reviews / "refused-target"

        # 运行中或接收会话还在等待时，先停止审阅
        process, _port = self.start_server(rid, "--port", "39863")
        self.assertNotEqual(_port, self.ledger_entry(rid, private=False).get("port"))
        self.assert_refused("先停止这份审阅", "move-in", rid)
        status = outside / ".annotation-server.json"
        saved = status.read_bytes()
        status.unlink()
        try:
            self.assert_refused("先停止这份审阅", "move-in", rid)
        finally:
            status.write_bytes(saved)
            status.chmod(0o600)
        self.stop_review(rid)
        process.wait(timeout=10)
        process, _port = self.start_server(private_rid)
        self.assert_refused("先停止这份审阅", "move-out", private_rid, "--to", str(target))
        self.stop_review(private_rid)
        process.wait(timeout=10)
        files = snapshot(outside)

        self.assert_refused("已在保险箱内", "move-in", private_rid)
        self.assert_refused("不在保险箱内", "move-out", rid, "--to", str(target))
        self.assert_refused("找不到这份审阅", "move-in", "0000000000000000")

        # 目标必须是新目录或空目录，不能在保险箱或 AE_HOME 内
        occupied = self.reviews / "occupied"
        occupied.mkdir()
        (occupied / "keep.txt").write_text("synthetic", encoding="utf-8")
        (self.reviews / "link-target").symlink_to(self.reviews / "elsewhere")
        for bad in (
            occupied,
            self.reviews / "link-target",
            self.reviews / "missing-parent" / "target",
            self.home / "inside-home",
            self.mount / "inside-vault",
        ):
            with self.subTest(target=bad.name):
                self.assert_refused("目标目录", "move-out", private_rid, "--to", str(bad))
        self.assertEqual((occupied / "keep.txt").read_text(encoding="utf-8"), "synthetic")

        # 目录里混有不该整体搬走的内容时拒绝
        for repository in (outside / ".git", outside / "sections" / ".git"):
            repository.mkdir(parents=True)
            self.assert_refused("git 仓库", "move-in", rid)
            repository.rmdir()
        (outside / "sections").rmdir()
        (outside / "link").symlink_to(source)
        self.assert_refused("符号链接", "move-in", rid)
        (outside / "link").unlink()
        source.rename(source.with_suffix(".bak"))
        self.assert_refused("找不到这份审阅的材料原件", "move-in", rid)
        self.assertEqual(snapshot(outside), files)

        locked = self.run_ae("vault", "lock")
        self.assertEqual(locked.returncode, 0, locked.stderr)
        self.assert_refused("保险箱已上锁", "move-in", rid)

    def test_overview_home_moves_reviews_with_a_second_confirmation(self):
        outside = self.reviews / "home-review"
        source, _script, rid = self.build_review(outside)
        _process, port, host = self.start_overview_home()
        status, started = self.request(port, "POST", "/api/overview/start", {"reviewId": rid}, host_id=host)
        self.assertEqual(status, 200, started)
        status, refused = self.request(port, "POST", "/api/vault/move-in", {"reviewId": rid}, host_id=host)
        self.assertEqual((status, refused["code"]), (409, "move-not-stopped"), refused)
        self.stop_review(rid)

        # 安全底线：缺宿主标识、跨源、错误 Host、错误类型和多余字段都拒绝
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "Content-Type": "application/json",
            "X-AE-Host": host,
        }
        for path, body in (
            ("/api/vault/move-in", {"reviewId": rid}),
            ("/api/vault/move-out", {"reviewId": rid, "to": str(self.reviews / "x")}),
        ):
            for changed in (
                {"X-AE-Host": "wrong"},
                {"Origin": "http://evil.example"},
                {"Host": "evil.example"},
                {"Content-Type": "text/plain"},
            ):
                with self.subTest(path=path, changed=changed):
                    status, sent, _raw = self.raw_request(port, "POST", path, body=body, headers={**headers, **changed})
                    self.assertGreaterEqual(status, 400)
                    self.assertNotIn("access-control-allow-origin", sent)
            for bad in ({}, {**body, "extra": 1}, {**body, "reviewId": "nope"}, [rid]):
                with self.subTest(path=path, body=bad):
                    status, _payload = self.request(port, "POST", path, bad, host_id=host)
                    self.assertEqual(status, 400)
        self.assertTrue(outside.is_dir())

        status, moved = self.request(port, "POST", "/api/vault/move-in", {"reviewId": rid}, host_id=host)
        self.assertEqual(status, 200, moved)
        self.assertEqual(moved["reviewId"], rid)
        self.assertIn(str(source), moved["originals"])
        self.assertRegex(moved["previousUrl"], r"^http://127\.0\.0\.1:\d+/$")
        self.assertFalse(outside.exists())
        self.assert_no_external_trace(rid, str(outside), outside.name, self.NAME)
        status, data = self.request(port, "GET", "/api/overview")
        row = next(item for item in data["reviews"] if item["reviewId"] == rid)
        self.assertTrue(row["private"])

        # 移出：第一次请求只返回确认凭据，凭据绑定审阅与目标，用一次即失效
        target = self.reviews / "home-target"
        status, refused = self.request(
            port, "POST", "/api/vault/move-out", {"reviewId": rid, "to": "relative/path"}, host_id=host
        )
        self.assertEqual((status, refused["code"]), (400, "move-target-invalid"))
        status, first = self.request(
            port, "POST", "/api/vault/move-out", {"reviewId": rid, "to": str(target)}, host_id=host
        )
        self.assertEqual(status, 200, first)
        self.assertEqual((first["stage"], first["target"]), ("confirm", str(target)))
        self.assertFalse(target.exists())
        token = first["token"]
        other = self.reviews / "other-target"
        for body in (
            {"reviewId": rid, "to": str(target), "token": "forged"},
            {"reviewId": rid, "to": str(other), "token": token},
            {"reviewId": rid, "to": str(target), "token": token},  # 上一次用错目标，凭据已作废
        ):
            status, refused = self.request(port, "POST", "/api/vault/move-out", body, host_id=host)
            self.assertEqual((status, refused["code"]), (409, "move-out-confirm"), refused)
        self.assertFalse(target.exists() or other.exists())
        status, first = self.request(
            port, "POST", "/api/vault/move-out", {"reviewId": rid, "to": str(target)}, host_id=host
        )
        body = {"reviewId": rid, "to": str(target), "token": first["token"]}
        status, moved = self.request(port, "POST", "/api/vault/move-out", body, host_id=host)
        self.assertEqual((status, moved.get("stage")), (200, "done"), moved)
        self.assertTrue((target / "review.json").is_file())
        status, refused = self.request(port, "POST", "/api/vault/move-out", body, host_id=host)
        self.assertEqual((status, refused["code"]), (409, "not-private"), refused)
        status, data = self.request(port, "GET", "/api/overview")
        row = next(item for item in data["reviews"] if item["reviewId"] == rid)
        self.assertFalse(row["private"])


@unittest.skipUnless(
    sys.platform == "darwin" and os.environ.get("AE_TEST_REAL_VAULT") == "1",
    "真实加密卷仅用于本机 macOS 验证（AE_TEST_REAL_VAULT=1），CI 跳过",
)
class MacVaultMoveTests(VaultMoveTests):
    """同一组用例在真实加密卷上重跑：保险箱与普通目录是不同设备，重命名和复制的行为与模拟后端不同。"""

    BACKEND = "hdiutil"


if __name__ == "__main__":
    unittest.main()
