"""构建提交阶段的保护（#260）：页面、清单与导出缓存在提交点之前失败或被 Ctrl+C 打断时恢复原样。

提交点 = 批注页码重映射完成。它之前出任何错（含 Ctrl+C）都把动过的文件恢复成构建前的内容，批注不动；
它之后出错则保留新页面与重映射后的批注页码，两者一致。恢复过程不被第二次 Ctrl+C 打断，
单个文件恢复失败不阻断其余文件，并在 stderr 里列出没恢复的文件。

接缝：build_viewer.build 的退出方式与审阅目录里的文件字节；fsutil.deferred_interrupts 的信号语义。
故障通过替换模块级函数注入（先例 test_vault_move 的 DRIVER）。
只用标准库：python3 -m unittest tests.test_build_commit
"""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import signal
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "fixtures" / "pptx"))
os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")  # 测试不碰用户真实的审阅台账

import build_viewer  # noqa: E402
import fsutil  # noqa: E402
import ledger  # noqa: E402
import notes_store  # noqa: E402
from tests.test_pptx_powerpoint import CACHE_NAME, BuildHelpers, FakePowerpoint  # noqa: E402

HTML_REPORT = ROOT / "fixtures" / "sample" / "report.html"


class DeferredInterruptTests(unittest.TestCase):
    """fsutil.deferred_interrupts：块内的 Ctrl+C 等块结束再生效；已有异常在传播时只保留它。"""

    def test_handler_is_installed_for_the_block_and_restored_afterwards(self):
        previous = signal.getsignal(signal.SIGINT)
        reached = []
        try:
            with self.assertRaises(KeyboardInterrupt):  # 块尾响应块内模拟的那次 Ctrl+C
                with fsutil.deferred_interrupts():
                    self.assertIsNot(signal.getsignal(signal.SIGINT), previous)
                    signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
                    reached.append(True)
        finally:
            signal.signal(signal.SIGINT, previous)
        self.assertEqual(reached, [True], "块内不被打断")
        self.assertIs(signal.getsignal(signal.SIGINT), previous)

    def test_previous_handler_is_restored_when_signal_signal_reports_none(self):
        previous = signal.getsignal(signal.SIGINT)
        real = signal.signal

        def reports_none(sig, handler):  # 旧处理器由 C 层设置时，signal.signal 的返回值是 None
            real(sig, handler)
            return None

        try:
            with mock.patch.object(fsutil.signal, "signal", reports_none):
                with fsutil.deferred_interrupts():
                    pass
            self.assertIs(signal.getsignal(signal.SIGINT), previous, "拿不到旧处理器的引用，也要把处理器装回去")
        finally:
            signal.signal(signal.SIGINT, previous)

    def test_a_handler_set_outside_python_is_left_alone(self):
        previous = signal.getsignal(signal.SIGINT)
        real_get = signal.getsignal
        with mock.patch.object(fsutil.signal, "getsignal", return_value=None):  # 不是从 Python 装上的
            with fsutil.deferred_interrupts():
                self.assertIs(real_get(signal.SIGINT), previous, "装不回去的处理器不接管")
        self.assertIs(signal.getsignal(signal.SIGINT), previous)

    def test_interrupt_inside_the_block_is_raised_after_it(self):
        completed = []
        with self.assertRaises(KeyboardInterrupt):
            with fsutil.deferred_interrupts():
                os.kill(os.getpid(), signal.SIGINT)
                time.sleep(0.05)
                completed.append(True)
        self.assertEqual(completed, [True], "先做完块内的事，再响应 Ctrl+C")

    def test_in_flight_exception_is_kept(self):
        class Boom(Exception):
            pass

        with self.assertRaises(Boom):
            try:
                raise Boom("最初的失败")
            finally:
                with fsutil.deferred_interrupts():
                    os.kill(os.getpid(), signal.SIGINT)
                    time.sleep(0.05)


class PublicationTests(unittest.TestCase):
    """发布失败时不能依赖剩余磁盘空间，也不能覆盖已取得锁的新一轮发布。"""

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.out = Path(root.name) / "review"
        self.report = Path(root.name) / "source.html"
        self.index = self.out / "index.html"
        self.manifest = self.out / "review.json"
        page = '<section class="page" data-page="1" data-key="alpha"><h2>One</h2></section>'
        self.report.write_text(page, encoding="utf-8")
        self.build()
        self.before = self.pair()
        self.report.write_text(page.replace("One", "Updated"), encoding="utf-8")

    def build(self):
        return build_viewer.build(self.report, None, self.out, no_scan_skills=True, locale="en")

    def pair(self):
        return self.index.read_bytes(), self.manifest.read_bytes()

    def test_no_free_space_left_while_replacing_manifest(self):
        mkstemp = tempfile.mkstemp
        full = False

        def simulate_full(*args, **kwargs):
            nonlocal full
            if kwargs.get("prefix") == ".review.json-":
                full = True
            if full:
                raise OSError(errno.ENOSPC, "synthetic disk full")
            return mkstemp(*args, **kwargs)

        with mock.patch("tempfile.mkstemp", side_effect=simulate_full), self.assertRaises(build_viewer.BuildError):
            self.build()
        self.assertTrue(full)
        self.assertEqual(self.pair(), self.before)
        self.assertEqual(list(self.out.glob(".publish-*")), [])

    def test_newer_publisher_after_unlock_is_not_rolled_back(self):
        lock = ledger.metadata_lock
        write = build_viewer.write_private
        failed = False
        changed = False

        def interrupt_writer(path, data):
            nonlocal failed
            if path == self.manifest:
                failed = True
                raise OSError("simulated failure publishing review.json")
            write(path, data)

        @contextlib.contextmanager
        def interleave(out, **kwargs):
            nonlocal changed
            try:
                with lock(out, **kwargs):
                    yield
            finally:
                if failed and not changed:
                    with lock(out, **kwargs):
                        changed = True
                        self.index.write_bytes(b"Another newer committed publication")
                        meta = json.loads(self.before[1])
                        meta["title"] = "newer"
                        self.manifest.write_text(json.dumps(meta))

        with (
            mock.patch.object(ledger, "metadata_lock", interleave),
            mock.patch.object(build_viewer, "write_private", side_effect=interrupt_writer),
            self.assertRaises(build_viewer.BuildError),
        ):
            self.build()
        self.assertTrue(changed)
        self.assertEqual(self.index.read_bytes(), b"Another newer committed publication")
        self.assertEqual(json.loads(self.manifest.read_bytes())["title"], "newer")


class CommitTests(BuildHelpers, FakePowerpoint):
    def rebuild(self, out: Path) -> tuple[int, str, str]:
        return self.cli("--rebuild", str(out))

    def interrupt_at(self, name: str):
        """写审阅目录里指定文件时按 Ctrl+C。"""
        real = build_viewer.write_private

        def interrupted(path, text):
            if path.name == name:
                raise KeyboardInterrupt
            return real(path, text)

        return mock.patch.object(build_viewer, "write_private", side_effect=interrupted)

    def test_interrupt_while_writing_restores_the_previous_pptx_review(self):
        self.controlled()
        out = self.root / "rv"
        code, _, stderr = self.cli("--report", str(self.deck), "--out", str(out))
        self.assertEqual(code, 0, stderr)
        before = self.saved(out)
        self.change_deck()
        with self.interrupt_at("review.json"):
            with self.assertRaises(KeyboardInterrupt):
                self.rebuild(out)
        self.assertEqual(self.saved(out), before)

    def test_interrupt_while_writing_restores_the_previous_export(self):
        out = self.powerpoint_review()
        before = self.saved(out)
        self.change_deck()
        with self.interrupt_at("review.json"):
            with self.assertRaises(KeyboardInterrupt):
                self.rebuild(out)
        self.assertEqual(self.saved(out), before, "新导出的 PDF 也回到上一次的内容")

    def test_interrupt_while_writing_restores_the_previous_html_review(self):
        report = self.root / "report.html"
        report.write_bytes(HTML_REPORT.read_bytes())
        out = self.root / "rv"
        code, _, stderr = self.cli("--report", str(report), "--out", str(out))
        self.assertEqual(code, 0, stderr)
        before = self.saved(out)
        report.write_text(HTML_REPORT.read_text(encoding="utf-8").replace("<h1>", "<h1>改过 ", 1), encoding="utf-8")
        with self.interrupt_at("review.json"):
            with self.assertRaises(KeyboardInterrupt):
                self.rebuild(out)
        self.assertEqual(self.saved(out), before)

    def test_switching_source_interrupted_while_writing_keeps_the_cached_export(self):
        self.controlled()
        out = self.powerpoint_review()
        before = self.saved(out)
        with self.interrupt_at("review.json"):
            with self.assertRaises(KeyboardInterrupt):
                self.cli("--rebuild", str(out), "--pptx-renderer", "libreoffice")
        self.assertEqual(self.saved(out), before, "改用 LibreOffice 的重建没完成：缓存的导出不能先被删掉")

    def test_interrupt_while_remapping_restores_pages_and_leaves_notes_alone(self):
        out = self.powerpoint_review()
        notes_before = self.write_note(out, "s260", 1)
        self.swap_slide_order()
        before = self.saved(out)
        with mock.patch.object(notes_store, "remap_pages", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.rebuild(out)
        self.assertEqual(self.saved(out), before, "批注页码没重映射：页面也退回上一版，两者一致")
        self.assertEqual((out / notes_store.NOTES_FILE).read_bytes(), notes_before)

    def test_failure_after_the_commit_point_keeps_pages_and_remapped_notes_together(self):
        out = self.powerpoint_review()
        self.write_note(out, "s260", 1)
        self.swap_slide_order()
        before = self.saved(out)
        with mock.patch.object(build_viewer, "register_review", side_effect=OSError("ledger down")):
            with self.assertRaises(OSError):
                self.rebuild(out)
        self.assertNotEqual(self.saved(out)["index.html"], before["index.html"], "重映射已提交：保留新页面")
        self.assertEqual(self.note_pages(out), {"n1": 2}, "批注跟着页面键挪到了新页码")
        self.assertEqual(ledger.read_manifest(out)["pages"][0]["key"], "s257")

    def test_notes_written_before_a_late_failure_stay_consistent_with_the_new_pages(self):
        out = self.powerpoint_review()
        self.write_note(out, "s260", 1)
        self.swap_slide_order()
        before = self.saved(out)
        with mock.patch.object(notes_store, "_append_log", side_effect=OSError("log disk full")):
            with self.assertRaises(OSError):
                self.rebuild(out)
        self.assertNotEqual(self.saved(out)["index.html"], before["index.html"])
        self.assertEqual(self.note_pages(out), {"n1": 2}, "notes.json 已落盘：不能再把页面退回去")

    def test_ctrl_c_exactly_after_notes_replace_keeps_the_remapped_review(self):
        out = self.powerpoint_review()
        self.write_note(out, "s260", 1)
        self.swap_slide_order()
        before = self.saved(out)
        replace = os.replace
        fired = []

        def interrupt(src, dst):
            replace(src, dst)
            if Path(dst) == out / notes_store.NOTES_FILE:
                fired.append(True)
                signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            with mock.patch.object(os, "replace", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
                self.rebuild(out)
        finally:
            signal.signal(signal.SIGINT, previous)
        self.assertEqual(fired, [True])
        self.assertEqual(self.note_pages(out), {"n1": 2})
        self.assertNotEqual(self.saved(out)["index.html"], before["index.html"])
        self.assertEqual(ledger.read_manifest(out)["pages"][1]["key"], "s260")
        self.assertIn('"remap"', (out / notes_store.LOG_FILE).read_text(encoding="utf-8"))

    def test_a_second_ctrl_c_during_restore_does_not_leave_the_review_half_restored(self):
        self.controlled()
        out = self.root / "rv"
        self.assertEqual(self.cli("--report", str(self.deck), "--out", str(out))[0], 0)
        before = self.saved(out)
        self.change_deck()
        real = os.replace
        pokes = []

        def poked(src, path):
            if not pokes and Path(src).parent.name.startswith(".publish-"):
                pokes.append(path.name)
                os.kill(os.getpid(), signal.SIGINT)  # 恢复第一个文件的时候又按了一次 Ctrl+C
                time.sleep(0.05)
            return real(src, path)

        with self.interrupt_at("review.json"), mock.patch.object(os, "replace", side_effect=poked):
            with self.assertRaises(KeyboardInterrupt):
                self.rebuild(out)
        self.assertEqual(pokes, ["index.html"], "恢复的第一个备份就是原来的对照页")
        self.assertEqual(self.saved(out), before, "恢复过程走完，三个文件都回到构建前")

    def test_restore_failure_lists_the_file_and_still_restores_the_others(self):
        self.controlled()
        out = self.powerpoint_review()
        before = self.saved(out)
        real = os.replace

        def failing(src, path):
            if Path(path).name == CACHE_NAME:  # 这次构建只删缓存，替换该路径就是恢复缓存
                raise OSError("disk full")
            return real(src, path)

        err = io.StringIO()
        with self.interrupt_at("review.json"), mock.patch.object(os, "replace", side_effect=failing):
            with redirect_stderr(err), self.assertRaises(KeyboardInterrupt):
                build_viewer.main(
                    ["--no-scan-skills", "--locale", "zh-CN", "--rebuild", str(out), "--pptx-renderer", "libreoffice"]
                )
        self.assertIn(CACHE_NAME, err.getvalue())
        self.assertIn("没能恢复", err.getvalue())
        after = self.saved(out)
        self.assertIsNone(after[CACHE_NAME], "恢复失败的文件如实列出：缓存没有写回")
        self.assertEqual(after["index.html"], before["index.html"], "排在它后面的文件照常恢复")
        self.assertEqual(after["review.json"], before["review.json"])


if __name__ == "__main__":
    unittest.main()
