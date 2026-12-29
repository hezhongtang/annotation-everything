"""PPT 审阅用本机 PowerPoint 导出画面（#260）：导出器协议、失败分类、清理与构建接入。

导出器接缝用伪造的 osascript（fixtures/pptx/fake_tools.write_fake_osascript）覆盖：它按场景文件
模拟 PowerPoint 的运行状态与已打开文稿，记录每次收到的脚本文本。构建接缝沿用 build_viewer.main。
不依赖本机 PowerPoint；真实导出另用合成 PPT 做真机验收。
只用标准库：python3 -m unittest tests.test_pptx_powerpoint
"""

from __future__ import annotations

import contextlib
import hashlib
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


if __name__ == "__main__":
    unittest.main()
