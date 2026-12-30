"""PPT 审阅用本机 PowerPoint 导出画面（#260）：导出器协议、失败分类、清理与构建接入。

导出器接缝用伪造的 osascript（fixtures/pptx/fake_tools.write_fake_osascript）覆盖：它按场景文件
模拟 PowerPoint 的运行状态与已打开文稿，记录每次收到的脚本文本。构建接缝沿用 build_viewer.main。
不依赖本机 PowerPoint；真实导出另用合成 PPT 做真机验收。
只用标准库：python3 -m unittest tests.test_pptx_powerpoint
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "fixtures" / "pptx"))
os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")  # 测试不碰用户真实的审阅台账

import build_viewer  # noqa: E402
import ledger  # noqa: E402
import pptx_powerpoint  # noqa: E402
import pptx_reader as pr  # noqa: E402
import pptx_report as pp  # noqa: E402
from fake_tools import blank_pdf, solid_png, write_fake_osascript, write_python_tool  # noqa: E402
import make_pptx as mp  # noqa: E402
import vault  # noqa: E402

BUNDLE_ID = "com.microsoft.Powerpoint"
EXPORTED_PDF = blank_pdf([(960, 540), (960, 540)])
CACHE_NAME = ".pptx-export.pdf"


class FakePowerpoint(unittest.TestCase):
    """伪造的 PowerPoint 环境：假 osascript 进 PATH，假应用包，临时 HOME 下的沙箱容器。

    HOME 必须显式指到临时目录：副本目录按 Path.home() 推导，测试不得碰真实的 PowerPoint 容器。
    """

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ae-pptx-powerpoint-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.scene_dir = self.root / "scene"
        write_fake_osascript(self.bin, self.scene_dir)
        app = self.root / "Applications" / "Microsoft PowerPoint.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": BUNDLE_ID}))
        home = self.root / "home"
        self.container = home / "Library" / "Containers" / BUNDLE_ID / "Data"
        self.container.mkdir(parents=True)
        self.deck = mp.build_sample(self.root / "季度 演示.pptx")
        for patcher in (
            mock.patch.dict(
                os.environ,
                PATH=str(self.bin) + os.pathsep + os.defpath,
                HOME=str(home),
                USERPROFILE=str(home),
            ),
            mock.patch.object(pptx_powerpoint, "POWERPOINT_CANDIDATES", (str(app),)),
            mock.patch.object(pptx_powerpoint, "supported", return_value=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def scene(self, **changes) -> dict:
        path = self.scene_dir / "scene.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data.update(changes)
        path.write_text(json.dumps(data), encoding="utf-8")
        return data

    def state(self) -> dict:
        return json.loads((self.scene_dir / "scene.json").read_text(encoding="utf-8"))

    def all_calls(self) -> list[str]:
        log = self.scene_dir / "calls.log"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [line.replace("\\n", "\n") for line in lines]

    def calls(self, marker: str) -> list[str]:
        return [line for line in self.all_calls() if marker in line]

    def export_call(self) -> str:
        (export,) = self.calls("as save as PDF")
        return export

    def export_path(self) -> Path:
        """主脚本打开的副本路径。"""
        return Path(re.search(r'POSIX file "([^"]+\.pptx)"', self.export_call()).group(1))

    def copy_name(self) -> str:
        return self.export_path().name

    def close_calls(self) -> list[str]:
        """清理阶段发出的关闭脚本（主脚本末尾那次不算）。"""
        return [
            c for c in self.all_calls() if "close (item 1 of |thePres|) saving no" in c and "as save as PDF" not in c
        ]

    def assert_closed(self) -> None:
        """清理阶段发过关闭脚本：按副本的全路径匹配到才关，关的是自己打开的那一份。"""
        closes = self.close_calls()
        self.assertTrue(closes, "主脚本没能关掉副本时，清理阶段补一次关闭")
        for close in closes:
            self.assertIn(f'set |thePres| to (every presentation whose full name is "{self.export_path()}")', close)
            self.assertNotIn(" in presentations", close, "集合遍历在真机上一直等不到回复")

    def leftover_copies(self) -> list[Path]:
        tmp = self.container / "tmp"
        return sorted(tmp.glob("ae-*")) if tmp.is_dir() else []


class ExportTests(FakePowerpoint):
    def test_refuses_a_source_already_open_under_an_alias(self):
        alias = self.root / "alias.pptx"
        os.link(self.deck, alias)
        self.scene(running=True, open=[str(alias)])
        with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
            pptx_powerpoint.export(self.deck)
        self.assertEqual(caught.exception.code, "sourceOpen")
        self.assertEqual(self.calls("save as PDF"), [])
        self.assertEqual(self.state()["open"], [str(alias)])

    def test_a_directory_collision_never_cleans_up_someone_elses_work(self):
        self.scene(running=False)
        other = self.container / "tmp" / "ae-existing"
        other.mkdir(parents=True)
        marker = other / "keep"
        marker.write_bytes(b"unrelated")
        with mock.patch.object(pptx_powerpoint.secrets, "token_hex", return_value="existing"):
            with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                pptx_powerpoint.export(self.deck)
        self.assertEqual(caught.exception.code, "copyFailed")
        self.assertTrue(marker.is_file())
        self.assertEqual(marker.read_bytes(), b"unrelated")
        self.assertEqual(self.calls("save as PDF"), [])
        self.assertEqual(self.calls("quit"), [])

    def test_exports_a_temporary_copy_by_unique_name_and_removes_it(self):
        original = self.deck.read_bytes()
        self.scene(running=False)

        data = pptx_powerpoint.export(self.deck)

        self.assertEqual(data, EXPORTED_PDF)
        script = self.export_call()
        copy = self.export_path()
        self.assertTrue(copy.name.startswith("ae-") and copy.name.endswith(".pptx"))
        self.assertNotEqual(copy.name, self.deck.name, "副本不用原稿名：不与审阅人打开的同名文稿混淆")
        self.assertIn("\topen |file0|\n", script)
        self.assertNotIn(
            "exists (", script, "exists (first … whose …) 在真机上只要有文稿开着就为真，不能用来等副本出现"
        )
        self.assertIn("save (item 1 of |thePres|) in |file1| as save as PDF", script)
        self.assertEqual(
            script.count(f'set |thePres| to (every presentation whose full name is "{copy}")'),
            2,
            "等副本出现时按全路径匹配，关闭前再匹配一次：保存要花时间，匹配结果可能过期",
        )
        self.assertIn("close (item 1 of |thePres|) saving no", script)
        self.assertIn(f"with timeout of {int(pptx_powerpoint.EXPORT_TIMEOUT)} seconds", script, "超时由 AE 判定")
        tell_block = script[script.index("tell application id") : script.index("end tell")]
        self.assertNotIn("POSIX file", tell_block, "文件引用在 tell 块外构造，块内只出现 |竖线| 变量")
        for forbidden in ("active presentation", " in presentations"):
            self.assertNotIn(
                forbidden, script, "不用活动文稿或集合遍历：前者随审阅人的操作变化，后者在真机上一直等不到回复"
            )
        self.assertNotRegex(script, r"presentation \d", "不用裸文稿序号：它会随审阅人的操作变化")
        self.assertTrue(copy.is_relative_to(self.container / "tmp"), "副本放进 PowerPoint 的沙箱容器")
        self.assertEqual(self.leftover_copies(), [], "导出后删除副本目录")
        self.assertEqual(self.deck.read_bytes(), original, "原稿不被改写")
        self.assertFalse(self.state()["running"], "PowerPoint 由这次导出启动，关闭副本后没有其他文稿时退出")

    def test_keeps_powerpoint_running_when_the_reviewer_already_had_it_open(self):
        other = "/Users/synthetic/别的文稿.pptx"
        self.scene(running=True, open=[other])
        before = self.calls("save as PDF")

        pptx_powerpoint.export(self.deck)

        self.assertEqual(len(self.calls("save as PDF")), len(before) + 1)
        self.assertEqual(self.state()["open"], [other], "审阅人打开的文稿不受影响")
        self.assertTrue(self.state()["running"], "PowerPoint 不是这次导出启动的，不退出")
        self.assertNotIn("quit", self.calls("save as PDF")[-1])
        self.assertNotIn("quit", "".join(self.calls("count of presentations")))

    def test_refuses_when_the_deck_is_open_in_powerpoint(self):
        self.scene(running=True, open=["/Users/synthetic/别的文稿.pptx", str(self.deck.resolve())])

        with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
            pptx_powerpoint.export(self.deck)

        self.assertEqual(caught.exception.code, "sourceOpen")
        self.assertIn(self.deck.name, caught.exception.detail)
        self.assertEqual(self.calls("save as PDF"), [], "原稿开着时不开始导出")
        (listing,) = self.calls("full name of presentation |i|")
        self.assertIn("repeat with |i| from 1 to (count of presentations)", listing, "按序号逐个读路径")
        self.assertNotIn(" in presentations", listing, "集合遍历在真机上一直等不到回复")
        self.assertEqual(self.leftover_copies(), [])
        self.assertEqual(len(self.state()["open"]), 2, "审阅人的文稿一份都不动")

    def test_refuses_on_an_office_lock_file_before_touching_powerpoint(self):
        self.deck.with_name("~$" + self.deck.name).write_bytes(b"lock")

        with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
            pptx_powerpoint.export(self.deck)

        self.assertEqual(caught.exception.code, "sourceOpen")
        self.assertFalse((self.scene_dir / "calls.log").exists(), "锁文件已经说明原稿开着，不必再查询")

    def test_failure_codes_leave_no_copy_behind(self):
        def restore_container():
            self.container.mkdir(parents=True, exist_ok=True)

        for label, code, reason, arrange in (
            ("not macos", "powerpointUnsupported", None, lambda: None),
            ("not installed", "noPowerpoint", None, lambda: None),
            ("no container", "noContainer", None, lambda: shutil.rmtree(self.container)),
            ("denied", "powerpointDenied", "-1743", lambda: (restore_container(), self.scene(mode="deny"))),
            ("refused", "powerpointOpenRefused", "-9074", lambda: (restore_container(), self.scene(mode="refuse"))),
            ("event timeout", "timeout", "PowerPoint", lambda: (restore_container(), self.scene(mode="event-timeout"))),
            ("script failed", "powerpointFailed", "boom", lambda: (restore_container(), self.scene(mode="fail"))),
            ("not a pdf", "powerpointFailed", "PDF", lambda: (restore_container(), self.scene(mode="not-pdf"))),
        ):
            with self.subTest(label=label):
                arrange()
                before = len(self.all_calls())
                patches = {
                    "not macos": mock.patch.object(pptx_powerpoint, "supported", return_value=False),
                    "not installed": mock.patch.object(pptx_powerpoint, "POWERPOINT_CANDIDATES", ()),
                }
                with patches.get(label, contextlib.nullcontext()):
                    with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                        pptx_powerpoint.export(self.deck)
                self.assertEqual(caught.exception.code, code)
                if reason:
                    self.assertIn(reason, caught.exception.detail)
                self.assertEqual(self.leftover_copies(), [])
                if label in patches or label == "no container":
                    self.assertEqual(len(self.all_calls()), before, "检测失败时不向 PowerPoint 发任何脚本")

        self.scene(mode="ok")
        restore_container()
        self.assertEqual(pptx_powerpoint.export(self.deck), EXPORTED_PDF, "平台与应用检测通过后照常导出")

    def test_timeout_closes_the_copy_before_removing_its_directory(self):
        self.scene(mode="hang")

        with mock.patch.object(pptx_powerpoint, "EXPORT_TIMEOUT", 0.5):
            with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                pptx_powerpoint.export(self.deck)

        self.assertEqual((caught.exception.code, caught.exception.detail), ("timeout", "PowerPoint"))
        self.assertIsNone(caught.exception.left_open)
        self.assert_closed()
        self.assertEqual(self.leftover_copies(), [])
        self.assertEqual(self.state()["open"], [], "副本已从 PowerPoint 关闭")

    def test_timeout_reports_a_copy_that_could_not_be_closed(self):
        self.scene(mode="hang", on_close="fail")

        with mock.patch.object(pptx_powerpoint, "EXPORT_TIMEOUT", 0.5):
            with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                pptx_powerpoint.export(self.deck)

        self.assertEqual(caught.exception.code, "timeout")
        name, directory = caught.exception.left_open
        self.assertTrue(name.startswith("ae-") and name.endswith(".pptx"))
        self.assertEqual(Path(directory), self.leftover_copies()[0], "关不掉时保留目录，不留下文件已删除的幽灵文稿")
        self.assertTrue(any(item.endswith("/" + name) for item in self.state()["open"]))

    def test_keyboard_interrupt_closes_the_copy_before_propagating(self):
        self.scene()
        real = pptx_powerpoint._osascript

        def interrupted(script, timeout):
            output = real(script, timeout)
            if "save as PDF" in script:  # 主脚本已发出、副本已打开，随后 Ctrl+C 结束了 osascript
                raise KeyboardInterrupt
            return output

        with mock.patch.object(pptx_powerpoint, "_osascript", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                pptx_powerpoint.export(self.deck)

        self.assert_closed()
        self.assertEqual(self.leftover_copies(), [])
        self.assertEqual(self.state()["open"], [])

    def test_a_second_ctrl_c_during_cleanup_does_not_leave_the_copy_behind(self):
        self.scene(mode="hang")
        real = pptx_powerpoint._close_copy

        def poked(bundle, name):
            os.kill(os.getpid(), signal.SIGINT)  # 清理副本的时候又按了一次 Ctrl+C
            time.sleep(0.05)
            return real(bundle, name)

        with (
            mock.patch.object(pptx_powerpoint, "EXPORT_TIMEOUT", 0.5),
            mock.patch.object(pptx_powerpoint, "_close_copy", side_effect=poked),
        ):
            with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                pptx_powerpoint.export(self.deck)

        self.assertEqual(caught.exception.code, "timeout", "最初的失败原因不被第二次 Ctrl+C 盖掉")
        self.assertIsNone(caught.exception.left_open)
        self.assert_closed()
        self.assertEqual(self.leftover_copies(), [])

    def test_refuses_when_the_source_is_saved_during_export(self):
        self.scene(mode="edit-source", edit=str(self.deck))

        with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
            pptx_powerpoint.export(self.deck)

        self.assertEqual(caught.exception.code, "sourceChanged")
        self.assertEqual(self.leftover_copies(), [])

    def test_a_failed_copy_leaves_no_directory_behind(self):
        self.scene(running=False)
        real = Path.write_bytes

        def no_space(path, data):
            if path.name.startswith("ae-") and path.suffix == ".pptx":
                raise OSError(28, "No space left on device")
            return real(path, data)

        with mock.patch.object(Path, "write_bytes", no_space):
            with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                pptx_powerpoint.export(self.deck)

        self.assertEqual((caught.exception.code, caught.exception.detail), ("copyFailed", "No space left on device"))
        self.assertEqual(self.calls("save as PDF"), [], "副本没写成时不向 PowerPoint 发主脚本")
        self.assertEqual(self.leftover_copies(), [], "副本没写成时不留下目录")

    def test_a_failed_quit_does_not_turn_a_successful_export_into_an_error(self):
        self.scene(running=False, on_quit="fail")

        data = pptx_powerpoint.export(self.deck)

        self.assertEqual(data, EXPORTED_PDF)
        self.assertEqual(self.leftover_copies(), [])

    def test_powerpoint_started_by_the_export_quits_after_a_failed_export_too(self):
        self.scene(running=False, mode="not-pdf")

        with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
            pptx_powerpoint.export(self.deck)

        self.assertEqual(caught.exception.code, "powerpointFailed")
        self.assertFalse(self.state()["running"], "这次导出启动的 PowerPoint，失败后也恢复到未运行")
        self.assertEqual(self.leftover_copies(), [])

    def test_a_copy_left_open_by_the_export_script_is_closed_before_its_directory_is_removed(self):
        self.scene(running=True, mode="leave-open")

        data = pptx_powerpoint.export(self.deck)

        self.assertEqual(data, EXPORTED_PDF)
        self.assertEqual(self.state()["open"], [], "清理阶段把主脚本没关掉的副本关上，再删目录")
        self.assertEqual(self.leftover_copies(), [])

    def test_a_copy_that_finishes_opening_after_a_timeout_is_still_closed(self):
        self.scene(running=True, mode="hang", late_open=True)
        with (
            mock.patch.object(pptx_powerpoint, "EXPORT_TIMEOUT", 0.5),
            mock.patch.object(pptx_powerpoint, "CLOSE_RETRY_SECONDS", 0.01),
        ):
            with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                pptx_powerpoint.export(self.deck)

        self.assertEqual((caught.exception.code, caught.exception.left_open), ("timeout", None))
        self.assertEqual(self.state()["open"], [], "PowerPoint 迟一步才打开的副本也要关掉")
        self.assertEqual(self.leftover_copies(), [])
        self.assertGreaterEqual(len(self.close_calls()), 2, "被中断的导出要连续两次确认副本不在，才删目录")

    def test_a_copy_the_cleanup_cannot_close_is_reported_and_kept(self):
        self.scene(running=True, mode="leave-open", on_close="stuck")

        with mock.patch.object(pptx_powerpoint, "CLOSE_RETRY_SECONDS", 0.01):
            with self.assertRaises(pptx_powerpoint.PowerpointError) as caught:
                pptx_powerpoint.export(self.deck)

        self.assertEqual(caught.exception.code, "powerpointLeftOpen")
        name, directory = caught.exception.left_open
        self.assertEqual(Path(directory), self.leftover_copies()[0], "关不掉时保留目录，不留下文件已删除的幽灵文稿")
        self.assertTrue(any(item.endswith("/" + name) for item in self.state()["open"]))


class BuildHelpers:
    """构建接缝的辅助：受控的 LibreOffice 渲染、假 pdftoppm、build_viewer.main 调用与产物读取。

    配合 FakePowerpoint 使用（tests.test_build_commit 也复用）。"""

    def setUp(self):
        super().setUp()
        self.rasterizer()

    def rasterizer(self):
        """假 pdftoppm：按 PDF 每页的 MediaBox 出图，页数与宽高比随输入变化（与真工具一致）。"""
        body = r"""import re
import sys
from pathlib import Path
sys.path.insert(0, @@FIXTURES@@)
import fake_tools
data = Path(sys.argv[-2]).read_bytes()
assert data.startswith(b"%PDF-"), "pdftoppm must receive a real PDF"
sizes = [(int(w), int(h)) for w, h in re.findall(rb"/MediaBox \[0 0 (\d+) (\d+)\]", data)]
for n, (w, h) in enumerate(sizes, 1):
    Path(f"{sys.argv[-1]}-{n}.png").write_bytes(fake_tools.solid_png(w, h))
""".replace("@@FIXTURES@@", repr(str(ROOT / "fixtures" / "pptx")))
        write_python_tool(self.bin, "pdftoppm", body)

    def controlled(self, slides: int = 2):
        """LibreOffice 路径的受控渲染：不依赖本机 soffice、字体工具。"""
        evidence = {
            "declared": [],
            "missing": [],
            "unresolved": [],
            "fallbacks": [],
            "installed": "ok",
            "pdf": None,
            "review": False,
            "warning": False,
        }
        for patcher in (
            mock.patch.object(pp, "render_slides", lambda pptx, workdir: [solid_png(16, 9)] * slides),
            mock.patch.object(pp, "font_evidence", lambda pptx, pdf: evidence),
            mock.patch.object(pp, "SOFFICE_CANDIDATES", ()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = build_viewer.main(["--no-scan-skills", "--locale", "zh-CN", *args])
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
                err.write(str(exc.code))
        return code, out.getvalue(), err.getvalue()

    def powerpoint_review(self, name: str = "rv") -> Path:
        out = self.root / name
        code, _, stderr = self.cli("--report", str(self.deck), "--out", str(out), "--pptx-renderer", "powerpoint")
        assert code == 0, stderr
        return out

    def change_deck(self, text: str = "新标题") -> None:
        parts = mp.sample_parts()
        parts["ppt/slides/slide10.xml"] = mp.slide_xml(text)
        mp.write_package(self.deck, parts)

    def saved(self, out: Path) -> dict[str, bytes | None]:
        return {
            name: (out / name).read_bytes() if (out / name).exists() else None
            for name in ("index.html", "review.json", CACHE_NAME)
        }

    def page_summary(self, out: Path) -> dict:
        page = (out / "index.html").read_text(encoding="utf-8")
        return json.JSONDecoder().raw_decode(page.split("const PPTX=", 1)[1])[0]

    def swap_slide_order(self) -> None:
        """交换两张幻灯片的顺序：页面键不变，页码互换。"""
        parts = mp.sample_parts()
        listing = '<p:sldIdLst><p:sldId id="260" r:id="rIdSecond"/><p:sldId id="257" r:id="rIdFirst"/></p:sldIdLst>'
        parts["ppt/presentation.xml"] = parts["ppt/presentation.xml"].replace(
            listing,
            '<p:sldIdLst><p:sldId id="257" r:id="rIdFirst"/><p:sldId id="260" r:id="rIdSecond"/></p:sldIdLst>',
        )
        mp.write_package(self.deck, parts)

    def write_note(self, out: Path, key: str, page: int) -> bytes:
        """在 notes.json 里放一条对着某页面键写的批注。"""
        import notes_store

        path = out / notes_store.NOTES_FILE
        path.write_text(
            json.dumps(
                {
                    "version": notes_store.SCHEMA_VERSION,
                    "rev": 1,
                    "updatedAt": "2026-12-29T00:00:00Z",
                    "notes": [
                        {
                            "id": "n1",
                            "page": page,
                            "key": key,
                            "title": "旧页名",
                            "text": "合成批注",
                            "target": "报告",
                            "pin": None,
                            "status": "open",
                            "at": "2026-12-29T00:00:00Z",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return path.read_bytes()

    def note_pages(self, out: Path) -> dict:
        import notes_store

        doc = json.loads((out / notes_store.NOTES_FILE).read_text(encoding="utf-8"))
        return {note["id"]: note["page"] for note in doc["notes"]}


class BuildTests(BuildHelpers, FakePowerpoint):
    """构建接缝：build_viewer.main 的退出码、诊断、产物与清单契约。LibreOffice 渲染与字体证据受控注入。"""

    def test_powerpoint_build_records_the_source_and_caches_the_export(self):
        out = self.powerpoint_review()

        renderer = ledger.read_manifest(out)["pptx"]["renderer"]
        self.assertEqual(renderer["source"], "powerpoint")
        self.assertEqual(renderer["tool"], "powerpoint+poppler")
        self.assertEqual(renderer["pages"], 2)
        self.assertEqual(renderer["pdfFingerprint"], hashlib.sha256(EXPORTED_PDF).hexdigest())
        self.assertEqual(renderer["pairedPptxFingerprint"], pr.read(self.deck)["fingerprint"])
        self.assertFalse(renderer["stale"])
        self.assertIn("visual", ledger.read_manifest(out)["pptx"]["unverified"], "导出成功不等于视觉核验通过")
        self.assertEqual((out / CACHE_NAME).read_bytes(), EXPORTED_PDF, "导出的 PDF 留在审阅目录供重建复用")
        self.assertEqual(build_viewer.resolve_sources(out), {"report": self.deck.resolve(), "script": None})
        manifest_text = (out / "review.json").read_text(encoding="utf-8")
        for forbidden in ("osascript", str(self.container), "/usr/bin"):
            self.assertNotIn(forbidden, manifest_text, "清单只记画面来源的类型，不保存可执行命令或本机路径")
        self.assertEqual(self.page_summary(out)["renderer"]["source"], "powerpoint")
        page = (out / "index.html").read_text(encoding="utf-8")
        self.assertNotIn(str(self.container), page)
        self.assertEqual(len(self.calls("save as PDF")), 1, "导出一次")

    def test_cli_and_banner_name_powerpoint_as_the_image_source(self):
        out = self.powerpoint_review()
        code, _, stderr = self.cli("--rebuild", str(out))
        self.assertEqual(code, 0, stderr)
        self.assertIn("PowerPoint", stderr)
        self.assertNotIn("画面可能过期", stderr)
        self.assertNotIn("外部 PDF", stderr)
        self.assertIn("未启动 PowerPoint", stderr, "复用导出时说明没有启动 PowerPoint")
        for locale, expected in (("zh-CN", "本机 PowerPoint"), ("en", "local PowerPoint")):
            warnings = build_viewer.pptx_warnings(ledger.read_manifest(out)["pptx"], locale)
            self.assertTrue(any(expected in line for line in warnings), locale)
            self.assertFalse(any("LibreOffice" in line or "外部 PDF" in line for line in warnings), locale)
        template = (SCRIPTS / "viewer_template.html").read_text(encoding="utf-8")
        self.assertIn('renderer.source==="powerpoint"', template, "横幅按来源分支")

    def test_rebuild_exports_again_when_the_deck_changes_and_never_when_it_does_not(self):
        out = self.powerpoint_review()
        first = self.page_summary(out)["renderer"]
        self.change_deck()

        code, _, stderr = self.cli("--rebuild", str(out))
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("画面可能过期", stderr)
        self.assertEqual(len(self.calls("save as PDF")), 2, "PPTX 变了：只跑一次 --rebuild 就重新导出")
        renderer = ledger.read_manifest(out)["pptx"]["renderer"]
        self.assertEqual(renderer["pairedPptxFingerprint"], pr.read(self.deck)["fingerprint"])
        self.assertFalse(renderer["stale"])
        self.assertEqual(ledger.read_manifest(out)["pages"][0]["title"], "新标题")
        self.assertNotEqual(renderer, first, "清单记录了新的导出")

        code, _, stderr = self.cli("--rebuild", str(out))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.calls("save as PDF")), 2, "PPTX 没变：不启动 PowerPoint")
        self.assertTrue(ledger.read_manifest(out)["pptx"]["renderer"]["reused"])
        self.assertIn("未启动 PowerPoint", stderr)

    def test_failed_export_keeps_the_previous_pdf_and_pages(self):
        out = self.powerpoint_review()
        self.change_deck()
        before = self.saved(out)
        for label, reason, arrange in (
            ("denied", "自动化权限", lambda: self.given(mode="deny")),
            ("timeout", "超时", lambda: self.given(mode="hang")),
            ("page count", "页数", lambda: self.given(pdf=[(960, 540)])),
            ("ratio", "宽高比", lambda: self.given(pdf=[(960, 540), (4, 3)])),
            ("source open", "关闭", self.office_lock),
            ("source saved", "保存", lambda: self.given(mode="edit-source", edit=str(self.deck))),
        ):
            with self.subTest(label=label), arrange():
                timeout = (
                    mock.patch.object(pptx_powerpoint, "EXPORT_TIMEOUT", 0.5)
                    if label == "timeout"
                    else contextlib.nullcontext()
                )
                with timeout:
                    code, _, stderr = self.cli("--rebuild", str(out))
                self.assertNotEqual(code, 0)
                self.assertIn(reason, stderr)
                self.assertNotIn("Traceback", stderr)
                self.assertEqual(self.saved(out), before, "原有 PDF、index.html 和 review.json 不变")
                self.assertEqual(self.leftover_copies(), [])

    def test_too_few_pages_points_at_hidden_slides(self):
        out = self.powerpoint_review()
        self.change_deck()
        before = self.saved(out)
        with self.given(pdf=[(960, 540)]):  # PowerPoint 导出 PDF 时不包含隐藏幻灯片：页数少于幻灯片数
            code, _, stderr = self.cli("--rebuild", str(out))

        self.assertNotEqual(code, 0)
        self.assertIn("隐藏幻灯片", stderr)
        self.assertNotIn("Traceback", stderr)
        self.assertEqual(self.saved(out), before, "原有 PDF、index.html 和 review.json 不变")
        self.assertEqual(self.leftover_copies(), [])

    @contextlib.contextmanager
    def given(self, **changes):
        """整份场景替换为给定设置（其余回到默认的「正常导出」）。"""
        self.scene_dir.joinpath("scene.json").write_text(
            json.dumps({"running": False, "open": [], "mode": "ok", **changes}), encoding="utf-8"
        )
        yield

    @contextlib.contextmanager
    def office_lock(self):
        """模拟 PowerPoint 打开原稿时留下的锁文件。"""
        lock = self.deck.with_name("~$" + self.deck.name)
        lock.write_bytes(b"lock")
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)

    def test_switching_sources_drops_the_cached_export(self):
        self.controlled()
        out = self.powerpoint_review()
        code, _, stderr = self.cli("--rebuild", str(out), "--pptx-renderer", "libreoffice")
        self.assertEqual(code, 0, stderr)
        renderer = ledger.read_manifest(out)["pptx"]["renderer"]
        self.assertEqual(renderer["source"], "libreoffice")
        self.assertNotIn("pdfFingerprint", renderer)
        self.assertFalse((out / CACHE_NAME).exists())

        other = self.powerpoint_review("rv2")
        pdf = self.root / "外部 画面.pdf"
        pdf.write_bytes(blank_pdf())
        code, _, stderr = self.cli("--rebuild", str(other), "--pptx-pdf", str(pdf))
        self.assertEqual(code, 0, stderr)
        renderer = ledger.read_manifest(other)["pptx"]["renderer"]
        self.assertEqual(renderer["source"], "external-pdf")
        self.assertEqual((other / ledger.read_manifest(other)["sources"]["pptxPdf"]).resolve(), pdf.resolve())
        self.assertFalse((other / CACHE_NAME).exists())

    def test_external_pdf_review_switches_to_powerpoint(self):
        pdf = self.root / "slides.pdf"
        pdf.write_bytes(blank_pdf())
        out = self.root / "rv"
        code, _, stderr = self.cli("--report", str(self.deck), "--out", str(out), "--pptx-pdf", str(pdf))
        self.assertEqual(code, 0, stderr)
        code, _, stderr = self.cli("--rebuild", str(out), "--pptx-renderer", "powerpoint")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ledger.read_manifest(out)["pptx"]["renderer"]["source"], "powerpoint")
        self.assertNotIn("pptxPdf", ledger.read_manifest(out)["sources"])
        pdf.unlink()
        code, _, stderr = self.cli("--rebuild", str(out))
        self.assertEqual(code, 0, "切到 PowerPoint 后重建不再需要原来的 PDF：" + stderr)

    def test_conflicting_source_arguments_are_rejected_before_touching_anything(self):
        out = self.root / "rv"
        code, _, stderr = self.cli(
            "--report", str(self.deck), "--out", str(out), "--pptx-renderer", "powerpoint", "--pptx-pdf", "x.pdf"
        )
        self.assertNotEqual(code, 0)
        self.assertIn("不能同时", stderr)
        self.assertFalse((self.scene_dir / "calls.log").exists())
        self.assertFalse((out / "review.json").exists())

    def test_private_review_refuses_powerpoint_before_copying_the_deck(self):
        with (
            mock.patch.dict(os.environ, AE_HOME=str(self.root / "vault-home"), AE_VAULT_BACKEND="fake"),
            mock.patch.object(vault.Vault, "status", return_value=vault.VaultStatus(True, True)),
        ):
            mount = vault.mount_path()
            mount.mkdir(parents=True)
            out = mount / "private"
            code, _, stderr = self.cli("--report", str(self.deck), "--out", str(out), "--pptx-renderer", "powerpoint")
        self.assertNotEqual(code, 0)
        self.assertIn("保险箱", stderr)
        self.assertIn("容器目录", stderr)
        self.assertFalse((self.scene_dir / "calls.log").exists(), "拒绝时不向 PowerPoint 发任何脚本")
        self.assertFalse((out / "index.html").exists())
        self.assertEqual(list((mount / "materials").iterdir()) if (mount / "materials").exists() else [], [])

    def test_other_platforms_get_an_unsupported_message(self):
        with mock.patch.object(pptx_powerpoint, "supported", return_value=False):
            code, _, stderr = self.cli(
                "--report", str(self.deck), "--out", str(self.root / "rv"), "--pptx-renderer", "powerpoint"
            )
        self.assertNotEqual(code, 0)
        self.assertIn("不支持", stderr)
        self.assertIn("--pptx-pdf", stderr, "指出仍可用的替代方式")
        self.assertFalse((self.scene_dir / "calls.log").exists())

    def test_renderer_option_requires_a_pptx(self):
        code, _, stderr = self.cli(
            "--report",
            str(ROOT / "fixtures" / "sample" / "report.html"),
            "--out",
            str(self.root / "rv"),
            "--pptx-renderer",
            "powerpoint",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("--pptx-renderer", stderr)
        self.assertFalse((self.scene_dir / "calls.log").exists())

    def test_default_build_hints_at_powerpoint_when_it_is_installed(self):
        self.controlled()
        report = ROOT / "fixtures" / "sample" / "report.html"
        cases = {
            "pptx": (self.deck, True),
            "html": (report, False),
        }
        for label, (source, hinted) in cases.items():
            with self.subTest(label=label):
                out = self.root / ("rv-" + label)
                code, _, stderr = self.cli("--report", str(source), "--out", str(out))
                self.assertEqual(code, 0, stderr)
                self.assertEqual("--pptx-renderer powerpoint" in stderr, hinted)
        out = self.powerpoint_review("rv-explicit")
        _, _, stderr = self.cli("--rebuild", str(out))
        self.assertNotIn("--pptx-renderer powerpoint", stderr, "已经选定来源的重建不再提示")

    def test_no_hint_without_powerpoint(self):
        self.controlled()
        with mock.patch.object(pptx_powerpoint, "POWERPOINT_CANDIDATES", ()):
            code, _, stderr = self.cli("--report", str(self.deck), "--out", str(self.root / "rv"))
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("--pptx-renderer", stderr)

    def test_no_hint_when_the_reviewer_chose_a_source_explicitly(self):
        self.controlled()
        code, _, stderr = self.cli(
            "--report", str(self.deck), "--out", str(self.root / "rv"), "--pptx-renderer", "libreoffice"
        )
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("--pptx-renderer powerpoint", stderr, "已经显式选了画面来源，不再提示")

    def test_a_tampered_cache_is_exported_again(self):
        out = self.powerpoint_review()
        (out / CACHE_NAME).write_bytes(b"%PDF-1.4 tampered")
        before = len(self.calls("save as PDF"))

        code, _, stderr = self.cli("--rebuild", str(out))

        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.calls("save as PDF")), before + 1, "缓存内容与记录的指纹不符时重新导出")
        self.assertEqual((out / CACHE_NAME).read_bytes(), EXPORTED_PDF)

    def test_unrelated_builds_never_delete_a_cache_named_file(self):
        for label in ("html", "external-pdf"):
            with self.subTest(label=label):
                out = self.root / label
                out.mkdir()
                pdf = out / CACHE_NAME
                pdf.write_bytes(EXPORTED_PDF)
                if label == "html":
                    inputs = ["--report", str(ROOT / "fixtures" / "sample" / "report.html")]
                else:
                    inputs = ["--report", str(self.deck), "--pptx-pdf", str(pdf)]
                code, _, stderr = self.cli("--out", str(out), *inputs)
                self.assertEqual(code, 0, stderr)
                self.assertTrue(pdf.is_file(), "同名文件不是本次构建的缓存")
                self.assertEqual(pdf.read_bytes(), EXPORTED_PDF)

    def test_switching_to_the_cache_as_external_pdf_retains_the_source(self):
        out = self.powerpoint_review()
        pdf = out / CACHE_NAME
        code, _, stderr = self.cli("--rebuild", str(out), "--pptx-pdf", str(pdf))
        self.assertEqual(code, 0, stderr)
        self.assertTrue(pdf.is_file())
        self.assertEqual(pdf.read_bytes(), EXPORTED_PDF)
        self.assertEqual(self.cli("--rebuild", str(out))[0], 0)
        self.assertEqual(ledger.read_manifest(out)["pptx"]["renderer"]["source"], "external-pdf")

    def test_export_cannot_overwrite_an_unrelated_cache_named_file(self):
        out = self.root / "rv"
        out.mkdir()
        cache = out / CACHE_NAME
        cache.write_bytes(b"unrelated")
        code, _, stderr = self.cli("--report", str(self.deck), "--out", str(out), "--pptx-renderer", "powerpoint")
        self.assertNotEqual(code, 0)
        self.assertIn(CACHE_NAME, stderr)
        self.assertEqual(cache.read_bytes(), b"unrelated")
        self.assertEqual(self.calls("save as PDF"), [])
        self.assertFalse((out / "review.json").exists())

    @unittest.skipIf(os.name == "nt", "创建符号链接需要 Windows 开发者模式")
    def test_cache_symlink_is_neither_followed_nor_replaced(self):
        self.controlled()
        out = self.powerpoint_review()
        pdf = out / CACHE_NAME
        outside = self.root / "outside.pdf"
        pdf.rename(outside)
        pdf.symlink_to(outside)
        before = self.saved(out)
        for args in ([], ["--pptx-renderer", "libreoffice"]):
            with self.subTest(args=args):
                code, _, stderr = self.cli("--rebuild", str(out), *args)
                self.assertNotEqual(code, 0)
                self.assertIn(CACHE_NAME, stderr)
                self.assertTrue(pdf.is_symlink())
                self.assertEqual(self.saved(out), before)
                self.assertEqual(outside.read_bytes(), EXPORTED_PDF)
        self.assertEqual(len(self.calls("save as PDF")), 1)

    def test_saving_the_source_during_rasterization_refuses_the_stale_images(self):
        out = self.powerpoint_review()
        self.change_deck()
        before = self.saved(out)
        rasterize = pp._rasterize

        def save_again(*args, **kwargs):
            result = rasterize(*args, **kwargs)
            self.change_deck("又保存了一次")
            return result

        with mock.patch.object(pp, "_rasterize", side_effect=save_again):
            code, _, stderr = self.cli("--rebuild", str(out))
        self.assertNotEqual(code, 0)
        self.assertIn("保存", stderr)
        self.assertEqual(self.saved(out), before)

    def test_reused_cache_changed_during_rasterization_is_not_committed(self):
        out = self.powerpoint_review()
        before = self.saved(out)
        rasterize = pp._rasterize

        def swap(*args, **kwargs):
            result = rasterize(*args, **kwargs)
            (out / CACHE_NAME).write_bytes(b"changed outside the build")
            return result

        with mock.patch.object(pp, "_rasterize", side_effect=swap):
            code, _, stderr = self.cli("--rebuild", str(out))
        self.assertNotEqual(code, 0)
        self.assertIn(CACHE_NAME, stderr)
        self.assertEqual(self.saved(out), {**before, CACHE_NAME: b"changed outside the build"})
        self.assertEqual(len(self.calls("save as PDF")), 1)

    def test_cli_names_the_copy_that_could_not_be_closed(self):
        out = self.powerpoint_review()
        self.change_deck()
        with self.given(mode="hang", on_close="fail"), mock.patch.object(pptx_powerpoint, "EXPORT_TIMEOUT", 0.5):
            code, _, stderr = self.cli("--rebuild", str(out))

        self.assertNotEqual(code, 0)
        last = self.calls("as save as PDF")[-1]  # 这个审阅目录导出过两次，副本以最后一次为准
        copy = Path(re.search(r'POSIX file "([^"]+\.pptx)"', last).group(1))
        self.assertIn(copy.name, stderr, "把没能关闭的副本名称告诉审阅人")
        self.assertIn(str(copy.parent), stderr, "连同保留下来的目录")
        self.assertNotIn("Traceback", stderr)


@unittest.skipUnless(
    sys.platform == "darwin"
    and shutil.which("osacompile")
    and any(
        (Path(item).expanduser() / "Contents" / "Info.plist").is_file()
        for item in pptx_powerpoint.POWERPOINT_CANDIDATES
    ),
    "需要 macOS、osacompile 和本机 Microsoft PowerPoint 的词典",
)
class AppleScriptCompiles(FakePowerpoint):
    """产品发出的每段脚本都用真实的 PowerPoint 词典编译一遍（只编译，不运行）。

    tell 块里的词按应用的词典解析：裸标识符 out、in 是它的枚举，会编译失败，真机上踩过。假 osascript
    不查词典，这条检查补上它漏掉的那一层。没装 PowerPoint 的机器和 CI 自动跳过。"""

    def test_every_script_the_product_emits_compiles_against_the_real_dictionary(self):
        self.scene(running=True, open=["/Users/synthetic/别的文稿.pptx"])
        pptx_powerpoint.export(self.deck)
        self.scene(running=True, open=["/Users/synthetic/别的文稿.pptx", str(self.deck.resolve())])
        with self.assertRaises(pptx_powerpoint.PowerpointError):
            pptx_powerpoint.export(self.deck)
        self.scene(running=False)
        pptx_powerpoint.export(self.deck)
        calls = self.all_calls()
        tags = {call.split("] ", 1)[0].lstrip("[") for call in calls}
        self.assertTrue(
            {"running", "list", "export", "close", "quit"} <= tags,
            f"没有覆盖到的分支：{{'running', 'list', 'export', 'close', 'quit'}} - {tags}",
        )
        scripts = list(dict.fromkeys(re.sub(r"^\[\w+\] ", "", call) for call in calls))

        with tempfile.TemporaryDirectory() as raw:
            for index, script in enumerate(scripts):
                with self.subTest(script=script.splitlines()[0][:60]):
                    done = subprocess.run(
                        ["osacompile", "-o", str(Path(raw) / f"s{index}.scpt"), "-e", script],
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    self.assertEqual(done.returncode, 0, done.stderr.strip()[-400:])


ACCEPTANCE_TOOL = ROOT / "tools" / "verify_pptx_powerpoint.py"


def _load_acceptance_tool():
    spec = importlib.util.spec_from_file_location("verify_pptx_powerpoint_tool", ACCEPTANCE_TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


VERIFY_TOOL = _load_acceptance_tool()

# 假 osascript：在测试临时目录生成，模拟 PowerPoint 文稿列表/打开/另存 PDF/按全路径关闭/退出与计数，
# 并在每次 close 时记录目标文件当时是否还在磁盘上（验证「先关后删」）。只用标准库。
ACCEPTANCE_FAKE_OSASCRIPT = r"""
import json
import re
import sys
import time
from pathlib import Path

scene_dir = Path(@@SCENE@@)
state_path = scene_dir / "state.json"
config_path = scene_dir / "config.json"
events_path = scene_dir / "events.jsonl"
state = json.loads(state_path.read_text(encoding="utf-8"))
config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
scripts = [sys.argv[i + 1] for i, arg in enumerate(sys.argv) if arg == "-e"]
text = "\n".join(scripts)


def log(event):
    with events_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def save():
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def fail(message):
    sys.stderr.write("execution error: Microsoft PowerPoint got an error: " + message + "\n")
    sys.exit(1)


if "repeat with |p| in presentations" in text or " in presentations" in text:
    fail("collection iteration is not allowed")
if "close every" in text or "active presentation" in text:
    fail("bulk or active-document close is not allowed")

delay_match = re.search(r"^\tdelay ([0-9]+\.[0-9]{3})$", text, re.MULTILINE)
delay_seconds = float(delay_match.group(1)) if delay_match else 0.0

if "running of application id" in text and "count of presentations" not in text and "|thePres|" not in text:
    log({"action": "running"})
    print("true" if state.get("running") else "false")
elif "\tquit\n" in text:
    log({"action": "quit", "open_count": len(state.get("open", []))})
    if config.get("on_quit") == "fail":
        fail("quit failed")
    if not state.get("open"):
        state["running"] = False
        save()
    print("ok")
elif 'whose name begins with "ae-"' in text:
    log({"action": "counts"})
    if config.get("on_counts") == "hang":
        time.sleep(60)
    if config.get("after_close") == "fail" and state.get("closed"):
        fail("unable to get final counts")
    if not state.get("running"):
        print("0 0 0")
    else:
        opened = state.get("open", [])
        ae_count = sum(1 for item in opened if Path(item).name.startswith("ae-"))
        print(f"1 {len(opened)} {ae_count}")
elif "close (item 1 of |thePres|) saving no" in text and "as save as PDF" not in text:
    match = re.search(r'set \|file0\| to POSIX file "([^"]+)"', text)
    if not match:
        fail("close script must bind |file0| via POSIX file")
    deck = match.group(1)
    log({"action": "close_attempt", "deck": deck, "exists_at_close": Path(deck).is_file()})
    mode = config.get("on_close", "ok")
    if mode == "hang":
        time.sleep(60)
    if mode == "fail":
        fail("close failed (-1)")
    if deck not in state.get("open", []):
        print("absent")
        sys.exit(0)
    if mode == "stuck":
        print("stuck")
        sys.exit(0)
    state["open"] = [item for item in state.get("open", []) if item != deck]
    state["closed"] = True
    save()
    print("closed")
elif "as save as PDF" in text:
    deck = re.search(r'set \|file0\| to POSIX file "([^"]+)"', text).group(1)
    target = re.search(r'set \|file1\| to POSIX file "([^"]+)"', text).group(1)
    log({"action": "export", "deck": deck, "deck_in_open": deck in state.get("open", [])})
    if deck not in state.get("open", []):
        fail("copy is not open")
    if delay_seconds:
        time.sleep(delay_seconds)
    Path(target).write_bytes(b"%PDF-1.4\n%synthetic acceptance\n%%EOF\n")
    print("saved")
elif "\topen |file0|\n" in text:
    deck = re.search(r'set \|file0\| to POSIX file "([^"]+)"', text).group(1)
    state["running"] = True
    if deck not in state.get("open", []):
        state.setdefault("open", []).append(deck)
    save()
    log({"action": "open", "deck": deck, "exists_at_open": Path(deck).is_file()})
    if delay_seconds:
        time.sleep(delay_seconds)
    if config.get("on_open") == "fail":
        fail("open refused (-9074)")
    print("opened")
else:
    fail("unrecognized script")
"""


class VerifyPowerpointScriptTests(unittest.TestCase):
    """tools/verify_pptx_powerpoint.py 的假 osascript 测试：不依赖本机真实 PowerPoint，跨平台可跑。"""

    SECRET_USER_DECK = "/synthetic-private/机密目录/用户的机密汇报-不要泄露.pptx"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ae-verify-script-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scene_dir = self.root / "scene"
        self.scene_dir.mkdir()
        self.fake_osascript = self.root / "bin" / "osascript"
        self.fake_osascript.parent.mkdir()
        body = ACCEPTANCE_FAKE_OSASCRIPT.replace("@@SCENE@@", repr(str(self.scene_dir)))
        self.fake_osascript.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
        self.fake_osascript.chmod(0o755)
        self.app = self.root / "Microsoft PowerPoint.app"
        (self.app / "Contents").mkdir(parents=True)
        (self.app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": BUNDLE_ID}))
        self.home = self.root / "home"
        self.container_tmp = self.home / "Library" / "Containers" / BUNDLE_ID / "Data" / "tmp"
        self.container_tmp.mkdir(parents=True)
        self.write_scene()

    def write_scene(self, running: bool = True, open_decks=None, **config) -> None:
        state = {"running": running, "open": list(open_decks or [])}
        (self.scene_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        (self.scene_dir / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def read_state(self) -> dict:
        return json.loads((self.scene_dir / "state.json").read_text(encoding="utf-8"))

    def events(self) -> list:
        path = self.scene_dir / "events.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def leftover_dirs(self) -> list:
        return sorted(p for p in self.container_tmp.iterdir() if p.name.startswith("ae-"))

    def cli(self, *args: str, outer_timeout: float = 20.0):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        # 新解释器不会继承父进程的 mock。仅替换被测模块的 sys，保留标准库的真实平台。
        runner = """
import sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv.pop(1))
import verify_pptx_powerpoint as tool
tool.sys = SimpleNamespace(platform="darwin", stdout=sys.stdout)
sys.exit(tool.main(sys.argv[1:]))
"""
        started = time.monotonic()
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                runner,
                str(ACCEPTANCE_TOOL.parent),
                "--osascript",
                str(self.fake_osascript),
                "--app",
                str(self.app),
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=outer_timeout,
            check=False,
            env=env,
        )
        return done.returncode, done.stdout, done.stderr, time.monotonic() - started

    def assert_all_checks_ok(self, stdout: str) -> None:
        lines = [line for line in stdout.splitlines() if line.startswith("check ")]
        self.assertEqual(len(lines), len(VERIFY_TOOL.CHECK_NAMES), stdout)
        for name in VERIFY_TOOL.CHECK_NAMES:
            self.assertTrue(any(line.startswith(f"check {name} ") and line.endswith("ok=True") for line in lines), name)
        self.assertIn("summary ok=True timeout=False", stdout)

    def assert_no_secret_leak(self, stdout: str, stderr: str) -> None:
        for text in (stdout, stderr):
            self.assertNotIn(self.SECRET_USER_DECK, text)
            self.assertNotIn("用户的机密汇报", text)
            self.assertNotIn("机密目录", text)
            self.assertNotIn(str(self.container_tmp), text)
            self.assertNotIn(str(self.home), text)

    def test_non_macos_skips_before_touching_anything(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "platform", "linux"):
            code = VERIFY_TOOL.main(
                [
                    "--osascript",
                    str(self.fake_osascript),
                    "--app",
                    str(self.app),
                    "--max-call-seconds",
                    "-1",
                ],
                out=buf,
            )
        self.assertEqual(code, 0)
        self.assertIn("ok=True reason=non_macos", buf.getvalue())
        self.assertEqual(self.events(), [], "非 macOS 跳过不得调用假 osascript")
        self.assertEqual(self.leftover_dirs(), [])

    def test_normal_run_keeps_user_documents_and_closes_before_deleting(self):
        self.write_scene(running=True, open_decks=[self.SECRET_USER_DECK])

        code, stdout, stderr, elapsed = self.cli()

        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(stderr, "")
        self.assertLess(elapsed, 15.0)
        self.assert_all_checks_ok(stdout)
        self.assert_no_secret_leak(stdout, stderr)

        state = self.read_state()
        self.assertEqual(state["open"], [self.SECRET_USER_DECK], "使用者原本打开的文稿原样保留")
        self.assertTrue(state["running"], "原本运行的 PowerPoint 不被退出")
        self.assertEqual(self.leftover_dirs(), [], "自己临时目录已删除")

        events = self.events()
        close_events = [e for e in events if e["action"] == "close_attempt"]
        self.assertTrue(close_events, "发出过关闭副本请求")
        for event in close_events:
            self.assertTrue(event["exists_at_close"], "每次 close 时目标临时文件仍在磁盘：先关后删")
            self.assertNotEqual(event["deck"], self.SECRET_USER_DECK, "关闭请求绝不指向使用者文稿")
            self.assertTrue(Path(event["deck"]).name.startswith("ae-"))
        self.assertFalse(any(e["action"] == "quit" for e in events), "原本运行的应用不收到 quit")
        self.assertTrue(all(e.get("deck_in_open", True) for e in events if e["action"] == "export"), "导出时副本已打开")

    def test_normal_run_with_empty_document_list_keeps_running_state(self):
        self.write_scene(running=True, open_decks=[])
        unrelated_file = self.container_tmp / "ae-unrelated.txt"
        unrelated_file.write_text("keep", encoding="utf-8")

        code, stdout, stderr, _ = self.cli()

        self.assertEqual(code, 0, stdout + stderr)
        self.assert_all_checks_ok(stdout)
        self.assertIn("metric docs_total_before=0", stdout)
        self.assertIn("metric docs_total_after=0", stdout)
        self.assertIn("metric ae_tmp_dirs_before=0", stdout)
        self.assertIn("metric ae_tmp_dirs_after=0", stdout)
        self.assertEqual(unrelated_file.read_text(encoding="utf-8"), "keep")
        self.assertTrue(self.read_state()["running"])

    def test_powerpoint_started_by_script_quits_when_idle(self):
        self.write_scene(running=False, open_decks=[])

        code, stdout, stderr, _ = self.cli()

        self.assertEqual(code, 0, stdout + stderr)
        self.assert_all_checks_ok(stdout)
        self.assertIn("metric powerpoint_running_before=False", stdout)
        self.assertIn("metric powerpoint_running_after=False", stdout)
        state = self.read_state()
        self.assertFalse(state["running"], "由脚本拉起的 PowerPoint 在关掉副本后恢复未运行")
        self.assertEqual(state["open"], [])
        self.assertTrue(any(e["action"] == "quit" for e in self.events()))
        self.assertEqual(self.leftover_dirs(), [])

    def test_hang_after_open_times_out_kills_child_and_cleans_own_copy(self):
        self.write_scene(running=True, open_decks=[self.SECRET_USER_DECK])

        code, stdout, stderr, elapsed = self.cli(
            "--hang-step", "export_pdf", "--max-call-seconds", "0.8", outer_timeout=12.0
        )

        self.assertLess(elapsed, 5.0, "挂住 60 秒的步骤必须在 0.8 秒上限附近终止并完成清理")
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("step export_pdf ok=False timeout=True", stdout)
        self.assertIn("timeout_step=export_pdf", stdout)
        self.assertIn("summary ok=False timeout=True", stdout)
        self.assert_no_secret_leak(stdout, stderr)

        state = self.read_state()
        self.assertEqual(state["open"], [self.SECRET_USER_DECK], "只关闭本脚本打开的副本，使用者的文稿保留")
        self.assertEqual(self.leftover_dirs(), [], "超时后副本目录已删除")
        close_events = [e for e in self.events() if e["action"] == "close_attempt"]
        self.assertTrue(
            close_events and all(e["exists_at_close"] for e in close_events), "先关后删在超时清理中同样成立"
        )
        for line in stdout.splitlines():
            if (
                line.startswith("check ")
                and not line.startswith("check export_completed ")
                and not line.startswith("check pdf_valid ")
            ):
                self.assertTrue(line.endswith("ok=True"), line)

    def test_hang_during_open_still_closes_copy_that_may_be_open(self):
        self.write_scene(running=True, open_decks=[self.SECRET_USER_DECK])

        code, stdout, stderr, elapsed = self.cli(
            "--hang-step", "open_copy", "--max-call-seconds", "0.8", outer_timeout=12.0
        )

        self.assertLess(elapsed, 6.0)
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("step open_copy ok=False timeout=True", stdout)
        self.assertIn("timeout_step=open_copy", stdout)
        self.assertEqual(sum(e["action"] == "close_attempt" for e in self.events()), 2)
        self.assertEqual(self.read_state()["open"], [self.SECRET_USER_DECK], "打开阶段超时遗留的副本也被关掉")
        self.assertEqual(self.leftover_dirs(), [])
        self.assert_no_secret_leak(stdout, stderr)

    def test_total_deadline_aborts_remaining_main_steps_but_still_cleans_up(self):
        self.write_scene(running=True, open_decks=[])

        code, stdout, stderr, elapsed = self.cli(
            "--total-seconds", "0.6", "--step-delay", "export_pdf=10", "--max-call-seconds", "30", outer_timeout=12.0
        )

        self.assertLess(elapsed, 6.0)
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("timeout_step=export_pdf timeout_kind=total_deadline", stdout)
        self.assertEqual(self.read_state()["open"], [])
        self.assertEqual(self.leftover_dirs(), [])

    def test_first_count_is_also_bounded_by_total_deadline(self):
        self.write_scene(on_counts="hang")
        code, stdout, stderr, _ = self.cli("--total-seconds", "0.6", outer_timeout=8.0)
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("timeout_step=state_before timeout_kind=total_deadline", stdout)
        self.assertEqual([e["action"] for e in self.events()], ["counts"])
        self.assertEqual(self.leftover_dirs(), [])

    def test_cleanup_timeout_keeps_copy_and_reports_the_failed_step(self):
        self.write_scene(on_close="hang")
        code, stdout, stderr, _ = self.cli("--cleanup-call-seconds", "0.5")
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("timeout_step=close_copy", stdout)
        self.assertIn("step close_copy ok=False timeout=True", stdout)
        self.assertEqual(len(self.leftover_dirs()), 1)
        self.assertTrue(Path(self.read_state()["open"][0]).is_file())

    def test_failed_count_and_failed_quit_cannot_report_success(self):
        self.write_scene(after_close="fail")
        code, stdout, stderr, _ = self.cli()
        self.assertEqual(code, 1, stdout + stderr)
        self.assertIn("check other_docs_untouched expected=0 actual=-1 ok=False", stdout)
        self.assertIn("step state_after ok=False", stdout)
        self.write_scene(running=False, on_quit="fail")
        code, stdout, stderr, _ = self.cli()
        self.assertEqual(code, 1, stdout + stderr)
        self.assertIn("step quit_idle ok=False", stdout)

    def test_interrupt_reaps_osascript_before_cleanup(self):
        with (
            mock.patch.object(VERIFY_TOOL.subprocess, "Popen") as popen,
            mock.patch.object(VERIFY_TOOL.os, "killpg", create=True) as killpg,
        ):
            child = popen.return_value
            child.communicate.side_effect = [KeyboardInterrupt(), (b"", b"")]
            with self.assertRaises(KeyboardInterrupt):
                VERIFY_TOOL._run_osascript("synthetic", "synthetic", 1)
            killpg.assert_called_once_with(child.pid, signal.SIGKILL)
            self.assertEqual(child.communicate.call_count, 2)

    def test_failed_close_query_never_counts_as_absence(self):
        self.write_scene(on_close="fail")
        code, stdout, stderr, _ = self.cli("--inject-fault", "own_copy_closed")
        self.assertEqual(code, 1, stdout + stderr)
        self.assertIn("check own_copy_closed expected=True actual=False ok=False", stdout)
        self.assertTrue(Path(self.read_state()["open"][0]).is_file())
        self.assert_no_secret_leak(stdout, stderr)

    def test_open_refused_failure_still_runs_cleanup_and_reports_step(self):
        self.write_scene(running=True, open_decks=[self.SECRET_USER_DECK], on_open="fail")

        code, stdout, stderr, _ = self.cli()

        self.assertEqual(code, 1, stdout + stderr)
        self.assertIn("step open_copy ok=False timeout=False", stdout)
        self.assertIn("error step=open_copy code=open_refused", stdout)
        self.assertNotIn("-9074", stdout + stderr, "只输出固定错误类别，不转发原始 stderr")
        self.assertEqual(self.read_state()["open"], [self.SECRET_USER_DECK])
        self.assertEqual(self.leftover_dirs(), [])
        self.assert_no_secret_leak(stdout, stderr)

    def test_unclosable_copy_is_never_deleted_before_close(self):
        self.write_scene(running=True, open_decks=[self.SECRET_USER_DECK], on_close="stuck")

        code, stdout, stderr, _ = self.cli()

        self.assertEqual(code, 1, stdout + stderr)
        self.assertIn("check own_copy_closed expected=True actual=False ok=False", stdout)
        self.assertIn("check workdir_removed expected=True actual=False ok=False", stdout)
        leftover = self.leftover_dirs()
        self.assertEqual(len(leftover), 1, "关不掉时保留目录，不制造文件已删除的幽灵文稿")
        self.assertEqual(len(list(leftover[0].glob("*.pptx"))), 1, "副本文件仍在磁盘上")
        self.assertIn(self.SECRET_USER_DECK, self.read_state()["open"])

    def test_evaluate_checks_each_counterexample_fails_only_its_own_check(self):
        metrics = VERIFY_TOOL._initial_metrics()
        metrics.update(
            copy_created=True,
            copy_opened=True,
            export_completed=True,
            pdf_valid=True,
            close_confirmed=True,
            workdir_removed=True,
            ae_open_docs_before=1,
            ae_open_docs_after=1,
            ae_tmp_dirs_before=2,
            ae_tmp_dirs_after=2,
            other_docs_delta=0,
            powerpoint_running_before=True,
            powerpoint_running_after=True,
        )
        base_expectations = VERIFY_TOOL.default_expectations(metrics)
        good = VERIFY_TOOL.evaluate_checks(metrics, base_expectations)
        self.assertEqual([c.name for c in good], list(VERIFY_TOOL.CHECK_NAMES))
        self.assertTrue(all(c.ok for c in good))

        for name in VERIFY_TOOL.CHECK_NAMES:
            with self.subTest(check=name, kind="actual"):
                broken = dict(metrics)
                field = VERIFY_TOOL.ACTUAL_FIELDS[name]
                broken[field] = (not broken[field]) if isinstance(broken[field], bool) else (broken[field] + 1)
                checks = VERIFY_TOOL.evaluate_checks(broken, base_expectations)
                self.assertEqual({c.name for c in checks if not c.ok}, {name})
            with self.subTest(check=name, kind="inject_fault"):
                expectations = VERIFY_TOOL.apply_fault_injection(base_expectations, [name])
                checks = VERIFY_TOOL.evaluate_checks(metrics, expectations)
                self.assertEqual({c.name for c in checks if not c.ok}, {name})
                self.assertEqual(sum(1 for c in checks if c.ok), len(VERIFY_TOOL.CHECK_NAMES) - 1)

    def test_evaluate_checks_does_not_confuse_bool_and_int(self):
        expectations = dict(VERIFY_TOOL.default_expectations({}), pdf_valid=1)
        checks = [c for c in VERIFY_TOOL.evaluate_checks({"pdf_valid": True}, expectations) if c.name == "pdf_valid"]
        self.assertEqual(len(checks), 1)
        self.assertFalse(checks[0].ok)

    def test_cli_inject_fault_fails_only_targeted_line_and_cleans_up(self):
        self.write_scene(running=True, open_decks=[self.SECRET_USER_DECK])

        for name in ("pdf_valid", "ae_open_docs_restored"):
            with self.subTest(check=name):
                code, stdout, stderr, _ = self.cli("--inject-fault", name, "--inject-fault", name)
                self.assertEqual(code, 1, stdout + stderr)
                check_lines = [line for line in stdout.splitlines() if line.startswith("check ")]
                failed = [line for line in check_lines if line.endswith("ok=False")]
                self.assertEqual(len(failed), 1, stdout)
                self.assertTrue(failed[0].startswith(f"check {name} "), failed[0])
                self.assertIn("summary ok=False timeout=False", stdout)
                self.assertIn("check own_copy_closed expected=True actual=True ok=True", stdout)
                self.assertIn("check workdir_removed expected=True actual=True ok=True", stdout)
                self.assertEqual(self.leftover_dirs(), [], "故障注入只改期望值，不影响清理")
                self.assertEqual(self.read_state()["open"], [self.SECRET_USER_DECK])
                self.assert_no_secret_leak(stdout, stderr)

    def test_list_checks_needs_no_powerpoint_and_scripts_avoid_unsafe_forms(self):
        buf = io.StringIO()
        code = VERIFY_TOOL.main(["--list-checks"], out=buf)
        self.assertEqual(code, 0)
        self.assertEqual(tuple(buf.getvalue().splitlines()), VERIFY_TOOL.CHECK_NAMES)
        self.assertEqual(self.events(), [])
        sample = Path("/tmp/ae-synthetic.pptx")
        pdf = Path("/tmp/ae-synthetic.pdf")
        for script in (
            VERIFY_TOOL.script_open_copy(BUNDLE_ID, sample),
            VERIFY_TOOL.script_export_pdf(BUNDLE_ID, sample, pdf),
            VERIFY_TOOL.script_close_copy(BUNDLE_ID, sample),
            VERIFY_TOOL.script_state_counts(BUNDLE_ID),
        ):
            self.assertNotIn(" in presentations", script)
            self.assertNotIn("active presentation", script)
            self.assertNotIn("close every", script)
            self.assertNotIn("exists (", script)


if __name__ == "__main__":
    unittest.main()
