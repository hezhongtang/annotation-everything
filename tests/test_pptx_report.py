"""PPTX 直接构建（#148）：渲染管线、对照页 parts、清单与格式路由。

fixture 由 fixtures/pptx/make_pptx.py 现场合成；渲染与字体工具输出全部受控注入
（伪造图像字节 / 假工具脚本），不依赖本机 LibreOffice、Poppler 或 fontconfig。
仅逐字矩形用例在有 Poppler GLib 和 pdfinfo 时额外覆盖其原生接口。真实渲染工具链留待 PR review 与 #153。
只用标准库：python3 -m unittest tests.test_pptx_report
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "fixtures" / "pptx"))
os.environ.setdefault("AE_HOME", tempfile.mkdtemp(prefix="ae-test-home-"))
_test_user = tempfile.mkdtemp(prefix="ae-test-user-")
os.environ.setdefault("HOME", _test_user)
os.environ.setdefault("USERPROFILE", _test_user)

os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")  # 测试不碰用户真实的审阅台账

import build_viewer  # noqa: E402
from fake_tools import blank_pdf, solid_png, text_pdf, write_python_tool
import ledger  # noqa: E402
import make_pptx as mp  # noqa: E402
import pptx_reader as pr  # noqa: E402
import pptx_report as pp  # noqa: E402
import vault
import vault_reviews

PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="ae-pptx-report-"))


class ControlledRenderMixin:
    """受控渲染接缝：替换 pptx_report 的外部工具调用，注入合成 PNG 与字体证据。"""

    def controlled(self, slides: int = 2, fonts: dict | None = None) -> mock._patch:
        images = [PNG_1PX] * slides
        renderer = mock.patch.object(pp, "render_slides", lambda pptx, workdir: images)
        evidence = mock.patch.object(
            pp,
            "font_evidence",
            lambda pptx, pdf: (
                fonts
                or {
                    "declared": [],
                    "missing": [],
                    "unresolved": [],
                    "fallbacks": [],
                    "installed": "ok",
                    "pdf": None,
                    "review": False,
                    "warning": False,
                }
            ),
        )
        renderer.start()
        evidence.start()
        self.addCleanup(renderer.stop)
        self.addCleanup(evidence.stop)
        return renderer


class PartsTests(ControlledRenderMixin, unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-pptx-parts-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_landscape_pages_follow_slide_order_size_and_orientation(self):
        self.controlled(slides=2)
        result = pp.parts(mp.build_sample(self.root / "sample.pptx"))

        self.assertEqual(result["title"], "相同😀&<")
        self.assertEqual(
            [(s["n"], s["key"]) for s in result["pages"]],
            [(1, "s260"), (2, "s257")],
            "页面顺序跟随演示文稿的 sldIdLst，页面键用持久幻灯片标识",
        )
        first = result["pages"][0]
        self.assertEqual(
            (first["w"], first["h"], first["orient"]), (1280.0, 720.0, "landscape"), "EMU 画布按 96dpi 折算成舞台像素"
        )
        self.assertTrue(first["stable"])
        for s in result["pages"]:
            self.assertIn('class="page pptx-page"', s["html"])
            self.assertIn('src="data:image/png;base64,', s["html"], "每页以渲染图负责视觉")

    def test_slide_names_prefer_title_text_then_first_line_then_name(self):
        self.controlled()
        styled = mp.styled_slide_xml().replace("合成占位符", "Title 1")
        title = styled.replace(
            "占位", "第一\u00a0部分</a:t></a:r><a:br/><a:r><a:t>说明</a:t></a:r></a:p><a:p><a:r><a:t>续"
        )
        for label, slide, expected in (
            ("late title", title, "第一 部分 说明 续"),
            ("centered", title.replace('type="title"', 'type="ctrTitle"'), "第一 部分 说明 续"),
            ("empty title", styled.replace("占位", " \u00a0 "), "标题甲标题乙"),
            ("no title", mp.slide_xml("首行\n下一行"), "首行"),
            ("no text", mp.slide_xml(), "合成标题"),
            ("blank", mp.slide_xml().replace("合成标题", ""), ""),
            ("long", styled.replace("占位", "长" * 62), "长" * 60),
        ):
            with self.subTest(label=label):
                parts = mp.sample_parts()
                parts["ppt/slides/slide10.xml"] = slide
                result = pp.parts(mp.write_package(self.root / "deck.pptx", parts))
                self.assertEqual(result["title"], expected)
                self.assertEqual(result["pages"][0]["title"], expected)
                self.assertIn(f'alt="{expected}"', result["pages"][0]["html"])

    def test_portrait_canvas_keeps_original_orientation(self):
        self.controlled(slides=2)
        result = pp.parts(mp.build_sample(self.root / "portrait.pptx", portrait=True))
        self.assertEqual(
            (result["pages"][0]["w"], result["pages"][0]["h"], result["pages"][0]["orient"]),
            (720.0, 1280.0, "portrait"),
        )

    def test_meta_records_identity_renderer_and_unverified_items(self):
        self.controlled(slides=2)
        path = mp.build_sample(self.root / "sample.pptx")
        result = pp.parts(path)

        meta = result["meta"]
        self.assertEqual(meta["fingerprint"], pr.read(path)["fingerprint"])
        self.assertEqual(meta["renderer"]["tool"], "libreoffice+poppler")
        self.assertEqual(meta["renderer"]["pages"], 2)
        self.assertEqual(meta["renderer"]["status"], "ok")
        self.assertIn("visual", meta["unverified"], "渲染成功也不自动标记视觉核验通过")
        self.assertEqual([s["key"] for s in meta["slides"]], ["s260", "s257"])
        self.assertTrue(meta["slides"][0]["notes"], "演讲者备注的存在性进入清单")

    def test_element_models_are_embedded_for_future_interaction(self):
        self.controlled(slides=2)
        result = pp.parts(mp.build_sample(self.root / "sample.pptx"))

        slide = result["meta"]["slides"][0]
        element = slide["elements"][0]
        self.assertEqual(element["key"], "e2")
        self.assertIn("capabilities", element, "元素带回写能力声明：渲染图不能成为回写依据")
        self.assertIn("geometry", element)
        self.assertIn(element["kind"], ("shape", "table", "picture", "group", "chart"))
        # 渲染图只是显示产物：页面 html 只含图像与幻灯片键，不携带源文件回写路径
        self.assertNotIn("writeback", result["pages"][0]["html"])
        self.assertNotIn(str(self.root), result["pages"][0]["html"])

    def test_all_image_sources_share_the_rendered_pdf_and_only_publish_positions(self):
        import subprocess

        data = text_pdf()
        pdf = self.root / "external.pdf"
        pdf.write_bytes(data)
        parts = mp.sample_parts()
        parts["ppt/slides/slide10.xml"] = mp.slide_xml("AB")
        report = mp.write_package(self.root / "deck.pptx", parts)
        images = [solid_png(16, 9)] * 2

        def render(path, workdir):
            (workdir / (path.stem + ".pdf")).write_bytes(data)
            return images

        def extract(cmd, *, stdout, timeout, cwd, **kwargs):
            self.assertEqual(Path(cmd[-2]).parent, cwd.resolve())
            self.assertEqual(Path(cmd[-2]).read_bytes(), data)
            self.assertEqual(cmd[-1], "2")
            self.assertGreater(timeout, 0)
            pages = [
                {
                    "width": 960,
                    "height": 540,
                    "chars": [
                        {"ch": "A", "rect": [80, 80, 90, 100]},
                        {"ch": "B", "rect": [90, 80, 100, 100]},
                        {"ch": "秘", "rect": [800, 400, 820, 420]},
                    ],
                },
                None,
            ]
            stdout.write(json.dumps(pages).encode())
            return subprocess.CompletedProcess(cmd, 0)

        self.controlled()
        with (
            mock.patch.object(pp, "render_slides", render),
            mock.patch.object(pp, "_powerpoint_export", return_value=(data, False)),
            mock.patch.object(pp, "_rasterize", return_value=images),
            mock.patch.object(pp.pptx_text, "sys", platform="linux", executable=sys.executable),
            mock.patch.object(subprocess, "run", side_effect=extract) as worker,
        ):
            for kwargs in ({}, {"pptx_pdf": pdf}, {"powerpoint": {"cache": self.root / "export.pdf"}}):
                with self.subTest(source=kwargs):
                    meta = pp.parts(report, **kwargs)["meta"]
                    view = build_viewer.pptx_view(meta)
                    para = view["slides"][0]["elements"][0]["paragraphs"][0]
                    self.assertEqual(para["text"], "AB")
                    self.assertEqual(len(para["boxes"]), 2)
                    self.assertNotIn("秘", json.dumps(view, ensure_ascii=False))
                    meta["renderer"]["stale"] = True
                    self.assertNotIn("boxes", build_viewer.pptx_view(meta)["slides"][0]["elements"][0]["paragraphs"][0])
        self.assertEqual(worker.call_count, 3)

    def test_layout_limits_source_text_including_whitespace_independently_of_pdf(self):
        parts = mp.sample_parts()
        parts["ppt/slides/slide10.xml"] = mp.slide_xml("A")
        model = pr.read(mp.write_package(self.root / "deck.pptx", parts))
        pages = [{"width": 960, "height": 540, "chars": [{"ch": "A", "rect": [80, 80, 90, 100]}]}, None]
        self.assertTrue(pp.pptx_text.model_boxes(model, pages))
        model["slides"][0]["elements"][0]["paragraphs"][0]["text"] += " " * pp.pptx_text.MAX_LAYOUT_PER_PAGE
        self.assertEqual(pp.pptx_text.model_boxes(model, pages), {})

    def test_layout_requires_matching_page_frames_and_explicit_zero_rotation(self):
        def pdfinfo(cmd, *, stdout, **kwargs):
            self.assertEqual(cmd[:6], ["pdfinfo", "-box", "-f", "1", "-l", "5"])
            for n in range(1, 6):
                stdout.write(f"Page   {n} MediaBox: 0 0 960 540\n".encode())
                size = "480 270" if n == 2 else "960 540"
                stdout.write(f"Page   {n} CropBox:  0 0 {size}\n".encode())
                if n != 4:
                    stdout.write(f"Page   {n} rot: {180 if n == 3 else 0}\n".encode())
            stdout.write(b"Page   5 rot: 0\n")
            return pp.pptx_text.subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(pp.pptx_text.subprocess, "run", side_effect=pdfinfo):
            self.assertEqual(pp.pptx_text._aligned_pages(self.root / "demo.pdf", 5), {0})

    def test_optional_extractor_failures_keep_element_text(self):
        import subprocess

        self.controlled()
        report = mp.build_sample(self.root / "sample.pptx")
        pdf = self.root / "external.pdf"
        pdf.write_bytes(blank_pdf([(16, 9)] * 2))

        def oversized(cmd, *, stdout, **kwargs):
            stdout.seek(pp.pptx_text.MAX_OUTPUT_BYTES)
            stdout.write(b"x")
            return subprocess.CompletedProcess(cmd, 0)

        with (
            mock.patch.object(pp, "_rasterize", return_value=[solid_png(16, 9)] * 2),
            mock.patch.object(pp.pptx_text, "sys", platform="linux", executable=sys.executable),
        ):
            for failure in (
                FileNotFoundError(),
                subprocess.TimeoutExpired("worker", 1),
                lambda cmd, **kw: subprocess.CompletedProcess(cmd, -11),
                oversized,
                lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0),
            ):
                with self.subTest(failure=failure), mock.patch.object(subprocess, "run", side_effect=failure) as worker:
                    meta = pp.parts(report, pptx_pdf=pdf)["meta"]
                    worker.assert_called_once()
                    para = build_viewer.pptx_view(meta)["slides"][0]["elements"][0]["paragraphs"][0]
                    self.assertEqual(para["text"], "相同😀&<")
                    self.assertNotIn("boxes", para)

    def test_reader_errors_surface_as_pptx_report_errors(self):
        self.controlled(slides=2)
        junk = self.root / "junk.pptx"
        junk.write_bytes(b"not a zip")
        with self.assertRaises(pp.PptxReportError) as caught:
            pp.parts(junk)
        self.assertEqual(caught.exception.code, "notZip")


class BuildIntegrationTests(ControlledRenderMixin, unittest.TestCase):
    """公开构建接缝：build_viewer.main 的退出码、诊断与产物（先例 test_docx_review）。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-pptx-build-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def build(self, report: Path, out: Path, *args: str) -> tuple[int, str, str]:
        return self.cli("--report", str(report), "--out", str(out), *args)

    def cli(self, *args: str) -> tuple[int, str, str]:
        o, e = io.StringIO(), io.StringIO()
        with redirect_stdout(o), redirect_stderr(e):
            try:
                code = build_viewer.main(["--no-scan-skills", "--locale", "zh-CN", *args])
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
                e.write(str(exc.code))
        return code, o.getvalue(), e.getvalue()

    def external_pdf(self, sizes=((16, 9), (16, 9))):
        pdf = self.root / "外部 画面.pdf"
        pdf.write_bytes(blank_pdf(sizes))
        images = [solid_png(w, h) for w, h in sizes]
        self.bin = self.root / "tools"
        self.bin.mkdir(exist_ok=True)
        write_python_tool(
            self.bin,
            "pdftoppm",
            "import sys\nfrom pathlib import Path\n"
            "assert b'%synthetic' in Path(sys.argv[-2]).read_bytes()\n"
            f"for n, image in enumerate({images!r}, 1):\n"
            "    Path(f'{sys.argv[-1]}-{n}.png').write_bytes(image)\n",
        )
        path = mock.patch.dict(os.environ, PATH=str(self.bin))
        soffice = mock.patch.object(pp, "SOFFICE_CANDIDATES", ())
        path.start()
        soffice.start()
        self.addCleanup(path.stop)
        self.addCleanup(soffice.stop)
        return pdf

    def test_external_pdf_without_office_keeps_pptx_model_and_notes(self):
        report = mp.build_sample(self.root / "deck.pptx")
        pdf = self.external_pdf()
        out = self.root / "rv"
        code, _, stderr = self.build(report, out, "--pptx-pdf", str(pdf))
        self.assertEqual(code, 0, stderr)
        self.assertIn("外部 PDF", stderr)
        self.assertNotIn("LibreOffice", stderr)
        m = ledger.read_manifest(out)
        renderer = m["pptx"]["renderer"]
        self.assertEqual(renderer["source"], "external-pdf")
        self.assertEqual(renderer["pdfFingerprint"], hashlib.sha256(pdf.read_bytes()).hexdigest())
        self.assertIn("visual", m["pptx"]["unverified"])
        self.assertEqual(m["pptx"]["slides"][0]["elements"], pr.read(report)["slides"][0]["elements"])
        self.assertEqual(m["pages"][0]["title"], "相同😀&<")
        self.assertEqual(build_viewer.resolve_sources(out), {"report": report.resolve(), "script": None})
        page = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn(base64.b64encode(solid_png()).decode(), page)
        self.assertIn("合成备注😀", page)
        self.assertNotIn(pdf.name, page)

    def test_native_text_layout_handles_line_separators_and_stale_images(self):
        # 两行可暴露矩形步长、空白占位和坐标原点错误。只调用可选布局库，出图仍走合成工具。
        import ctypes.util

        if sys.platform == "darwin":
            if not any(Path(p, "libpoppler-glib.dylib").exists() for p in ("/opt/homebrew/lib", "/usr/local/lib")):
                self.skipTest("未安装 Poppler GLib")
        elif not sys.platform.startswith("linux") or not ctypes.util.find_library("poppler-glib"):
            self.skipTest("本机无受支持的 Poppler GLib")
        pdfinfo = shutil.which("pdfinfo")
        if not pdfinfo:
            self.skipTest("本机无 pdfinfo")
        parts = mp.sample_parts()
        parts["ppt/slides/slide10.xml"] = mp.slide_xml("ABCD")
        report = mp.write_package(self.root / "deck.pptx", parts)
        pdf = self.external_pdf()
        (self.bin / "pdfinfo").symlink_to(Path(pdfinfo).resolve())
        model = pr.read(report)
        for case in ({"cropped": True}, {"rotated": True}):
            with self.subTest(case=case):
                pdf.write_bytes(text_pdf(**case))
                self.assertEqual(pp.pptx_text.slide_boxes(pdf, model, workdir=self.root, env=None), {})
        pdf.write_bytes(text_pdf())
        out = self.root / "rv"

        def paragraph():
            html = (out / "index.html").read_text(encoding="utf-8")
            manifest = (out / "review.json").read_text(encoding="utf-8")
            self.assertNotIn("PDF-ONLY", html + manifest)
            self.assertNotIn('"boxes"', manifest)
            self.assertNotIn('"_boxes"', manifest)
            view = json.JSONDecoder().raw_decode(html.split("const PPTX=", 1)[1])[0]
            return view["slides"][0]["elements"][0]["paragraphs"][0]

        code, _, err = self.build(report, out, "--pptx-pdf", str(pdf))
        self.assertEqual(code, 0, err)
        p = paragraph()
        self.assertEqual(p["text"], "ABCD")
        self.assertIn("boxes", p)
        a, b, c, d = p["boxes"]
        self.assertAlmostEqual(a[0], 80 / 960, places=4)
        self.assertLess(a[0], b[0])
        self.assertLess(c[0], d[0])
        self.assertAlmostEqual(c[1] - a[1], 24 / 540, places=4)
        # 只改另一页，原页仍可逐字匹配，但旧 PDF 已不能用来选字。
        parts["ppt/slides/slide2.xml"] = mp.slide_xml("改动")
        mp.write_package(report, parts)
        code, _, err = self.cli("--rebuild", str(out))
        self.assertEqual(code, 0, err)
        self.assertTrue(ledger.read_manifest(out)["pptx"]["renderer"]["stale"])
        self.assertNotIn("boxes", paragraph())

    def test_font_diagnostic_paths_stay_in_the_manifest(self):
        report = mp.build_sample(self.root / "deck.pptx")
        pdf = self.external_pdf()
        out = self.root / "rv"
        error = f"pdffonts timed out: {self.root / 'private' / '.tmp' / 'source.pdf'}"
        flags = {"installed": "ok", "review": True, "warning": True}
        self.controlled(fonts={**flags, "pdf": {"error": error}})
        code, _, stderr = self.build(report, out, "--pptx-pdf", str(pdf))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ledger.read_manifest(out)["pptx"]["fonts"]["pdf"]["error"], error)
        page = (out / "index.html").read_text(encoding="utf-8")
        summary = json.JSONDecoder().raw_decode(page.split("const PPTX=", 1)[1])[0]
        self.assertEqual(summary["fonts"], flags)
        self.assertFalse("source.pdf" in page)

    def test_external_pdf_allows_short_edge_pixel_rounding_in_both_orientations(self):
        for portrait in (False, True):
            with self.subTest(portrait=portrait):
                parts = mp.sample_parts(portrait=portrait)
                parts["ppt/presentation.xml"] = (
                    parts["ppt/presentation.xml"].replace("12192000", "2743200").replace("6858000", "1543050")
                )
                report = mp.write_package(self.root / "small.pptx", parts)
                # 3 × 1.6875 英寸，Poppler 将 253.125 px 向上取整到 254。
                pdf = self.external_pdf([(254, 450) if portrait else (450, 254)] * 2)
                pdf.write_bytes(blank_pdf([(121.5, 216) if portrait else (216, 121.5)] * 2))
                code, _, stderr = self.build(report, self.root / "rv", "--pptx-pdf", str(pdf))
                self.assertEqual(code, 0, stderr)

    def test_oversized_slide_fails_before_external_rasterization(self):
        parts = mp.sample_parts()
        parts["ppt/presentation.xml"] = parts["ppt/presentation.xml"].replace("12192000", "51206401")
        report = mp.write_package(self.root / "oversized.pptx", parts)
        pdf = self.external_pdf()
        code, _, stderr = self.build(report, self.root / "rv", "--pptx-pdf", str(pdf))
        self.assertNotEqual(code, 0)
        self.assertIn("sldSz", stderr)
        self.assertIn("尺寸上限", stderr)

    def test_bad_external_pdf_never_replaces_a_working_review(self):
        report = mp.build_sample(self.root / "deck.pptx")
        out = self.root / "rv"
        self.controlled()
        self.assertEqual(self.build(report, out)[0], 0)
        saved = {p: p.read_bytes() for p in (out / "index.html", out / "review.json")}
        for case, sizes, reason in (
            ("count", [(16, 9)], "页数"),
            ("later page", [(16, 9), (4, 3)], "宽高比"),
            ("not PDF", [], "有效的 PDF"),
            ("missing", [], "读取"),
            ("wrong report", [], "--pptx-pdf"),
        ):
            with self.subTest(case=case):
                pdf = self.external_pdf(sizes)
                if case == "not PDF":
                    pdf.write_bytes(b"%synthetic but not PDF")
                elif case == "missing":
                    pdf.unlink()
                src = ROOT / "fixtures/sample/report.html" if case == "wrong report" else report
                code, _, stderr = self.build(src, out, "--pptx-pdf", str(pdf))
                self.assertNotEqual(code, 0)
                self.assertIn(reason, stderr)
                self.assertNotIn("Traceback", stderr)
                for path, original in saved.items():
                    self.assertTrue(path.read_bytes() == original, path.name)

    def test_rebuild_keeps_pdf_and_warns_until_the_pdf_changes(self):
        report = mp.build_sample(self.root / "deck.pptx")
        pdf = self.external_pdf()
        out = self.root / "rv"
        self.assertEqual(self.build(report, out, "--pptx-pdf", str(pdf))[0], 0)
        before = ledger.read_manifest(out)
        parts = mp.sample_parts()
        parts["ppt/slides/slide10.xml"] = mp.slide_xml("新标题")
        mp.write_package(report, parts)
        for _ in range(2):
            code, _, stderr = self.cli("--rebuild", str(out))
            self.assertEqual(code, 0, stderr)
            self.assertIn("画面可能过期", stderr)
            current = ledger.read_manifest(out)
            self.assertEqual(current["reviewId"], before["reviewId"])
            self.assertEqual(current["pages"][0]["title"], "新标题")
            self.assertTrue(current["pptx"]["renderer"]["stale"])
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertTrue(json.JSONDecoder().raw_decode(html.split("const PPTX=", 1)[1])[0]["renderer"]["stale"])
        replacement = pdf.rename(self.root / "updated.pdf")
        code, _, stderr = self.cli("--rebuild", str(out))
        self.assertNotEqual(code, 0)
        self.assertIn("PDF", stderr)
        replacement.write_bytes(blank_pdf())
        code, _, stderr = self.cli("--rebuild", str(out), "--pptx-pdf", str(replacement))
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("画面可能过期", stderr)
        self.assertFalse(ledger.read_manifest(out)["pptx"]["renderer"]["stale"])

    @unittest.skipUnless(os.name == "posix", "fake 保险箱测试需要 POSIX")
    def test_private_review_keeps_pdf_and_raster_staging_in_vault(self):
        report = mp.build_sample(self.root / "deck.pptx")
        pdf = self.external_pdf()
        with (
            mock.patch.dict(os.environ, AE_HOME=str(self.root / "home"), AE_VAULT_BACKEND="fake"),
            mock.patch.object(vault.Vault, "status", return_value=vault.VaultStatus(True, True)),
        ):
            mount = vault.mount_path()
            mount.mkdir(parents=True)
            out = mount / "private"
            write_python_tool(
                self.bin,
                "pdftoppm",
                "import sys, os\nfrom pathlib import Path\n"
                f"root = Path({str(mount / '.tmp')!r})\n"
                "for p in [*sys.argv[-2:], os.environ['TMPDIR'], os.environ['TEMP'], os.environ['TMP']]:\n"
                "    assert Path(p).resolve().is_relative_to(root)\n"
                f"for n in (1, 2): Path(f'{{sys.argv[-1]}}-{{n}}.png').write_bytes({solid_png()!r})\n",
            )
            code, _, message = self.build(report, out, "--pptx-pdf", str(pdf))
            self.assertEqual(code, 0, message)
            manifest = ledger.read_manifest(out)
            copy = Path(manifest["sourcesAbs"]["pptxPdf"])
            self.assertTrue(copy.is_relative_to(mount / "materials"))
            self.assertEqual(copy.read_bytes(), pdf.read_bytes())
            self.assertEqual(list((mount / ".tmp").iterdir()), [])
            self.assertEqual(list(self.root.glob("*.pdf")), [pdf])
            bad = {
                **manifest,
                "sources": {"report": manifest["sources"]["report"]},
                "sourcesAbs": {"pptxPdf": str(pdf)},
            }
            with self.assertRaises(vault.VaultError):
                vault_reviews.require_materials(out, bad)
            pdf.unlink()
            code, _, message = self.cli("--rebuild", str(out))
            self.assertEqual(code, 0, message)
            self.assertEqual(ledger.read_manifest(out)["sourcesAbs"]["pptxPdf"], str(copy))

    def test_external_script_does_not_replace_a_slide_title(self):
        self.controlled()
        parts = mp.sample_parts()
        parts["ppt/slides/slide10.xml"] = mp.styled_slide_xml().replace("合成占位符", "Title 1")
        report = mp.write_package(self.root / "deck.pptx", parts)
        script = self.root / "script.md"
        script.write_text(
            "### 第 1 页｜甲\n**讲法**\n外部讲稿\n\n### 第 2 页｜乙\n**讲法**\n合成正文\n", encoding="utf-8"
        )
        out = self.root / "rv"
        code, _, stderr = self.build(report, out, "--script", str(script))
        self.assertEqual(code, 0, stderr)
        self.assertEqual(ledger.read_manifest(out)["pages"][0]["title"], "占位")
        self.assertIn("外部讲稿", (out / "index.html").read_text(encoding="utf-8"))

    def test_pptx_builds_review_page_directly_case_insensitive(self):
        self.controlled(slides=2)
        for name in ("deck.pptx", "DECK.PPTX", "mixed.Pptx"):
            with self.subTest(name=name):
                out = self.root / ("rv-" + name)
                code, stdout, stderr = self.build(mp.build_sample(self.root / name), out)
                self.assertEqual(code, 0, stderr)
                self.assertIn("index.html", stdout)

    def test_manifest_and_page_data(self):
        self.controlled(slides=2)
        out = self.root / "rv"
        code, _o, stderr = self.build(mp.build_sample(self.root / "deck.pptx"), out)
        self.assertEqual(code, 0, stderr)
        m = json.loads((out / "review.json").read_text(encoding="utf-8"))
        self.assertEqual(m["format"], {"report": "pptx", "version": pp.FORMAT_VERSION})
        self.assertEqual(
            [(p["n"], p["key"], p["orient"]) for p in m["pages"]], [(1, "s260", "landscape"), (2, "s257", "landscape")]
        )
        self.assertEqual(m["pptx"]["fingerprint"], pr.read(self.root / "deck.pptx")["fingerprint"])
        self.assertIn("visual", m["pptx"]["unverified"])
        page = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn('class=\\"page pptx-page\\"', page)
        self.assertNotIn("__PPTX__", page)

    def test_ppt_gets_conversion_guidance_not_html_reading(self):
        legacy = self.root / "old.ppt"
        legacy.write_bytes(b"\xd0\xcf\x11\xe0legacy binary")
        code, _o, stderr = self.build(legacy, self.root / "rv")
        self.assertNotEqual(code, 0)
        self.assertIn("转换为 .pptx", stderr)
        self.assertNotIn("UnicodeDecodeError", stderr, "不落入 UTF-8/HTML 分支")

    def test_html_report_still_builds_without_pptx_metadata(self):
        out = self.root / "rv"
        code, _o, stderr = self.build(ROOT / "fixtures" / "sample" / "report.html", out)
        self.assertEqual(code, 0, stderr)
        m = json.loads((out / "review.json").read_text(encoding="utf-8"))
        self.assertNotIn("format", m, "HTML 审阅保持没有 format 字段")

    def test_missing_renderer_is_an_executable_failure(self):
        with (
            mock.patch.object(pp, "find_soffice", lambda: None),
            mock.patch.object(pp, "font_evidence", lambda p, d: None),
        ):
            code, _o, stderr = self.build(mp.build_sample(self.root / "deck.pptx"), self.root / "rv")
        self.assertNotEqual(code, 0)
        self.assertIn("LibreOffice", stderr, "工具缺失给出安装指引")
        self.assertIn("--pptx-pdf", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_external_pdf_timeout_points_to_poppler_without_office(self):
        report = mp.build_sample(self.root / "deck.pptx")
        pdf = self.external_pdf()
        write_python_tool(self.bin, "pdftoppm", "import time\ntime.sleep(4)")
        with mock.patch.object(pp, "RASTER_TIMEOUT", 0.2):
            for locale in ("zh-CN", "en"):
                with self.subTest(locale=locale):
                    code, _, stderr = self.build(report, self.root / "rv", "--pptx-pdf", str(pdf), "--locale", locale)
                    self.assertNotEqual(code, 0)
                    self.assertIn("pdftoppm", stderr)
                    self.assertNotIn("LibreOffice", stderr)


class CompatibilityTests(ControlledRenderMixin, unittest.TestCase):
    """格式版本契约与服务能力：旧版本机制面对 pptx 明确拒绝，本版本声明能力。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-pptx-compat-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def build_one(self, out: Path) -> Path:
        self.controlled(slides=2)
        code = 0
        o, e = io.StringIO(), io.StringIO()
        with redirect_stdout(o), redirect_stderr(e):
            try:
                code = build_viewer.main(
                    [
                        "--report",
                        str(mp.build_sample(self.root / "deck.pptx")),
                        "--out",
                        str(out),
                        "--no-scan-skills",
                        "--locale",
                        "zh-CN",
                    ]
                )
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        assert code == 0, e.getvalue()
        return out / "review.json"

    def test_ledger_accepts_pptx_v1_and_refuses_future_versions(self):
        manifest_path = self.build_one(self.root / "rv")
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIsNone(ledger.unsupported_format(m), "本版本认得 pptx v1")
        m["format"]["version"] = pp.FORMAT_VERSION + 1
        manifest_path.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        self.assertIn("不支持", ledger.unsupported_format(m), "更高版本元数据明确拒绝")

        old_style = dict(m)
        old_style.pop("format")
        old_style.pop("pptx")
        self.assertIsNone(ledger.unsupported_format(old_style), "旧 HTML 审阅继续按无 format 处理")

    def test_legacy_manifest_without_pptx_support_is_refused_not_read_as_html(self):
        # 旧版本的 REPORT_FORMATS 没有 pptx：模拟旧代码视角，未知格式必须明确拒绝
        with mock.patch.object(ledger, "REPORT_FORMATS", {"html": 0, "docx": 1}):
            problem = ledger.unsupported_format({"format": {"report": "pptx", "version": 1}})
        self.assertIsNotNone(problem)
        self.assertIn("pptx", problem)

    def test_service_declares_pptx_feature(self):
        import serve

        self.assertIn("pptx", serve.FEATURES)

    def test_pptx_warning_list_separator_follows_locale(self):
        # 未核验项列表的分隔符进词典：英文逗号空格、中文顿号，不带语言判断的硬编码
        meta = {"renderer": {"pages": 3}, "unverified": ["visual", "fonts"]}
        en = build_viewer.pptx_warnings(meta, "en")
        zh = build_viewer.pptx_warnings(meta, "zh-CN")
        self.assertIn("page-by-page visual verification, font evidence", "".join(en))
        self.assertNotIn("、", "".join(en), "英文警告不得混入中文顿号")
        self.assertIn("逐页视觉核验、字体证据", "".join(zh))

    def test_page_embeds_pptx_summary_and_old_service_block(self):
        self.build_one(self.root / "rv")
        page = (self.root / "rv" / "index.html").read_text(encoding="utf-8")
        self.assertIn('const PPTX={"v": 1,', page)
        self.assertIn("viewer.pptx.oldService", page, "页面带旧服务阻断提示的词典 key")
        self.assertIn("pptxBlocked", page, "旧服务写入阻断逻辑进入页面")

    def test_report_check_refuses_pptx_explicitly(self):
        import report_check

        with self.assertRaises(report_check.UsageError) as caught:
            report_check.check_report(mp.build_sample(self.root / "deck.pptx"), locale="zh-CN")
        self.assertIn("演示文稿", str(caught.exception))
        self.assertNotIn("UnicodeDecodeError", str(caught.exception))


class RenderPipelineTests(unittest.TestCase):
    """真实工具管线的错误路径：伪造 soffice / pdftoppm 脚本注入 PATH（先例 test_pptx_fonts）。

    不依赖本机是否装了 LibreOffice；成功路径的集成验证留待 PR review 与 #153 的真实渲染。
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-pptx-render-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.pptx = mp.build_sample(self.root / "deck.pptx")
        self.workdir = self.root / "work"
        self.workdir.mkdir()

    def tool(self, name: str, body: str):
        write_python_tool(self.bin, name, body)

    def isolated(self):
        """PATH 只保留伪造 bin 与系统 defpath；屏蔽各平台 LibreOffice / Poppler 默认候选位置。"""
        empty = str(self.root / "no-such-install")
        patcher = mock.patch.dict(
            os.environ,
            {
                "PATH": str(self.bin) + os.pathsep + os.defpath,
                "ProgramFiles": empty,
                "ProgramFiles(x86)": empty,
                "ProgramW6432": empty,
                "LOCALAPPDATA": empty,
                "USERPROFILE": empty,
                "ProgramData": empty,
            },
        )
        candidates = mock.patch.object(pp, "SOFFICE_CANDIDATES", ())
        patcher.start()
        candidates.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(candidates.stop)

    def fake_soffice(self):
        """伪造 soffice：按 --outdir 参数把合成 PDF 复制到输出目录。"""
        pdf = self.fake_pdf()
        self.tool(
            "soffice",
            (
                "import shutil, sys\n"
                "from pathlib import Path\n"
                "outdir = Path(sys.argv[sys.argv.index('--outdir') + 1])\n"
                "stem = Path(sys.argv[-1]).stem\n"
                f"shutil.copyfile({str(pdf)!r}, outdir / (stem + '.pdf'))\n"
            ),
        )

    def fake_pdf(self, pages: int = 2) -> Path:
        pdf = self.root / f"synthetic-{pages}.pdf"
        pdf.write_bytes(blank_pdf([(960, 540)] * pages))
        return pdf

    def test_missing_tools_have_actionable_codes(self):
        self.isolated()
        for code in ("noRenderer", "noRasterizer"):
            with self.subTest(code=code):
                if code == "noRasterizer":
                    self.fake_soffice()
                with self.assertRaises(pp.PptxReportError) as caught:
                    pp.render_slides(self.pptx, self.workdir)
                self.assertEqual(caught.exception.code, code)

    def test_conversion_failure_and_empty_output_are_distinct(self):
        self.isolated()
        self.tool("soffice", "import sys\nsys.stderr.write('boom\\n')\nsys.exit(1)")
        with self.assertRaises(pp.PptxReportError) as caught:
            pp.render_slides(self.pptx, self.workdir)
        self.assertEqual(caught.exception.code, "convertFailed")
        self.assertIn("boom", caught.exception.detail)

        self.tool("soffice", "import sys\nsys.exit(0)")  # 成功但不产出 PDF：同样按转换失败报
        with self.assertRaises(pp.PptxReportError) as caught:
            pp.render_slides(self.pptx, self.workdir)
        self.assertEqual(caught.exception.code, "convertFailed")

        self.fake_soffice()
        self.tool("pdftoppm", "import sys\nsys.exit(0)")
        with self.assertRaises(pp.PptxReportError) as caught:
            pp.render_slides(self.pptx, self.workdir)
        self.assertEqual(caught.exception.code, "emptyOutput", "pdftoppm 没产出页面图像时报空输出")

    def test_raster_failure_reports_tool_stderr(self):
        self.isolated()
        self.fake_soffice()
        self.tool("pdftoppm", "import sys\nsys.stderr.write('raster-boom\\n')\nsys.exit(3)")
        with self.assertRaises(pp.PptxReportError) as caught:
            pp.render_slides(self.pptx, self.workdir)
        self.assertEqual(caught.exception.code, "rasterFailed")
        self.assertIn("raster-boom", caught.exception.detail)

    def test_timeout_is_reported_not_hung(self):
        self.isolated()
        self.tool("soffice", "import time\ntime.sleep(5)")
        with mock.patch.object(pp, "SOFFICE_TIMEOUT", 0.3):
            with self.assertRaises(pp.PptxReportError) as caught:
                pp.render_slides(self.pptx, self.workdir)
        self.assertEqual(caught.exception.code, "timeout")

    def test_pipeline_uses_high_resolution_and_returns_pages_in_order(self):
        self.isolated()
        self.fake_soffice()
        self.tool(
            "pdftoppm",
            (
                "import sys\n"
                "from pathlib import Path\n"
                "assert int(sys.argv[sys.argv.index('-r') + 1]) >= 150, sys.argv\n"
                "prefix = Path(sys.argv[-1])\n"
                "for n in (1, 2):\n"
                "    Path(f'{prefix}-{n}.png').write_bytes(b'PDFPAGE')\n"
            ),
        )
        images = pp.render_slides(self.pptx, self.workdir)
        self.assertEqual(images, [b"PDFPAGE", b"PDFPAGE"])

    def test_windows_tool_discovery_handles_spaces_and_chinese_paths(self):
        pf = self.root / "Program Files"
        la = self.root / "Users" / "张伟 办公" / "AppData" / "Local"
        soffice_exe = pf / "LibreOffice" / "program" / "soffice.exe"
        soffice_com = pf / "LibreOffice" / "program" / "soffice.com"
        soffice_exe.parent.mkdir(parents=True)
        soffice_exe.write_bytes(b"exe")
        soffice_com.write_bytes(b"com")
        pdftoppm_exe = pf / "poppler-24.08.0" / "Library" / "bin" / "pdftoppm.exe"
        pdftoppm_exe.parent.mkdir(parents=True)
        pdftoppm_exe.write_bytes(b"ppm")

        env = {
            "PATH": "",
            "ProgramFiles": str(pf),
            "ProgramFiles(x86)": str(self.root / "no-x86"),
            "ProgramW6432": str(self.root / "no-w64"),
            "LOCALAPPDATA": str(la),
            "USERPROFILE": str(self.root / "Users" / "张伟 办公"),
            "ProgramData": str(self.root / "no-pd"),
        }
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(pp, "SOFFICE_CANDIDATES", ()),
            mock.patch.object(pp.fsutil, "is_windows", return_value=True),
        ):
            self.assertEqual(pp.find_soffice(), str(soffice_com))
            self.assertEqual(pp.find_rasterizer(), str(pdftoppm_exe))

        # ProgramFiles 不存在时回退到含中文用户名的 LOCALAPPDATA\Programs
        local_soffice = la / "Programs" / "LibreOffice" / "program" / "soffice.exe"
        local_soffice.parent.mkdir(parents=True)
        local_soffice.write_bytes(b"exe")
        local_ppm = la / "Programs" / "poppler" / "bin" / "pdftoppm.exe"
        local_ppm.parent.mkdir(parents=True)
        local_ppm.write_bytes(b"ppm")
        env["ProgramFiles"] = str(self.root / "missing-pf")
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(pp, "SOFFICE_CANDIDATES", ()),
            mock.patch.object(pp.fsutil, "is_windows", return_value=True),
        ):
            self.assertEqual(pp.find_soffice(), str(local_soffice))
            self.assertEqual(pp.find_rasterizer(), str(local_ppm))

    def test_render_slides_handles_chinese_paths_spaces_and_utf8_stderr(self):
        self.isolated()
        cjk_dir = self.root / "张伟 汇报"
        cjk_dir.mkdir()
        cjk_pptx = mp.build_sample(cjk_dir / "季度 演示.pptx")
        cjk_work = cjk_dir / "渲染 输出"
        cjk_work.mkdir()
        self.fake_soffice()
        self.tool(
            "pdftoppm",
            (
                "import sys\n"
                "from pathlib import Path\n"
                "prefix = Path(sys.argv[-1])\n"
                "for n in (1, 2):\n"
                "    Path(f'{prefix}-{n}.png').write_bytes(b'CJKPAGE')\n"
            ),
        )
        self.assertEqual(pp.render_slides(cjk_pptx, cjk_work), [b"CJKPAGE", b"CJKPAGE"])

        self.tool(
            "soffice", ("import sys\nsys.stderr.buffer.write('中文错误：路径含空格\\n'.encode('utf-8'))\nsys.exit(1)\n")
        )
        with self.assertRaises(pp.PptxReportError) as caught:
            pp.render_slides(cjk_pptx, cjk_work)
        self.assertEqual(caught.exception.code, "convertFailed")
        self.assertIn("中文错误：路径含空格", caught.exception.detail)

    def test_page_count_mismatch_stops_the_build(self):
        images = [PNG_1PX]  # 只有 1 张渲染图，源里有 2 张幻灯片
        with (
            mock.patch.object(pp, "render_slides", lambda p, w: images),
            mock.patch.object(pp, "font_evidence", lambda p, d: None),
        ):
            with self.assertRaises(pp.PptxReportError) as caught:
                pp.parts(self.pptx)
        self.assertEqual(caught.exception.code, "pageCount")


class FontEvidenceTests(unittest.TestCase):
    """转换前声明字体与转换后 PDF 字体证据：受控 fc-list / pdffonts 输出（先例 test_pptx_fonts）。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-pptx-fonts-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.pptx = mp.build_sample(self.root / "deck.pptx")
        self.pdf = self.root / "rendered.pdf"
        self.pdf.write_bytes(b"%PDF synthetic")
        patcher = mock.patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.defpath})
        patcher.start()
        self.addCleanup(patcher.stop)

    def tool(self, name: str, body: str):
        write_python_tool(self.bin, name, body)

    def evidence(self, pdf: Path | None | object = ...) -> dict:
        # Ellipsis 表示默认用渲染 PDF；显式传 None 才是不做转换后对照
        return pp.font_evidence(self.pptx, self.pdf if pdf is ... else pdf)

    def explicit_font_deck(self, name: str = "explicit.pptx") -> Path:
        """单页 deck：全部 run 显式声明同一字体，unresolved 与主题备选为空。"""
        run = '<a:r><a:rPr lang="en-US"><a:latin typeface="Synthetic Sans"/></a:rPr><a:t>explicit text</a:t></a:r>'
        parts = {
            "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<Types xmlns="{mp.CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/></Types>',
            "_rels/.rels": '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<Relationships xmlns="{mp.PKG_REL}"><Relationship Id="rIdDeck" Type="{mp.R}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
            "ppt/presentation.xml": '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<p:presentation xmlns:p="{mp.P}" xmlns:r="{mp.R}"><p:sldIdLst><p:sldId id="257" r:id="rIdFirst"/></p:sldIdLst>'
            '<p:sldSz cx="12192000" cy="6858000"/></p:presentation>',
            "ppt/_rels/presentation.xml.rels": '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<Relationships xmlns="{mp.PKG_REL}"><Relationship Id="rIdFirst" Type="{mp.R}/slide" Target="slides/slide1.xml"/></Relationships>',
            "ppt/slides/slide1.xml": '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<p:sld xmlns:p="{mp.P}" xmlns:a="{mp.A}" xmlns:r="{mp.R}"><p:cSld><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="显式字体页"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="914400" y="914400"/><a:ext cx="5486400" cy="914400"/></a:xfrm></p:spPr>'
            f"<p:txBody><a:bodyPr/><a:lstStyle/><a:p>{run}</a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:sld>",
        }
        return mp.write_package(self.root / name, parts)

    def test_missing_and_found_declared_fonts_are_recorded(self):
        self.tool("fc-list", "import sys\nsys.stdout.buffer.write('完全无关的字体\\n'.encode('utf-8'))")
        evidence = self.evidence(pdf=None)
        self.assertEqual([d["font"] for d in evidence["declared"]], ["Synthetic Sans"])
        self.assertEqual(evidence["missing"], ["Synthetic Sans"], "声明字体未检出按缺失记录")
        self.assertEqual(evidence["installed"], "ok")
        self.assertTrue(evidence["review"], "有缺失就要人工核查")

        self.tool("fc-list", "print('Synthetic Sans, Synthetic Sans Regular')")
        self.pptx = self.explicit_font_deck()
        evidence = self.evidence(pdf=None)
        self.assertEqual(evidence["missing"], [])
        self.assertFalse(evidence["review"], "声明齐全、全部显式且枚举正常时清单层面不触发核查")

    def test_fc_list_failure_keeps_declarations_and_marks_unknown(self):
        self.tool("fc-list", "import sys\nsys.exit(7)")
        evidence = self.evidence(pdf=None)
        self.assertEqual(evidence["installed"], "failed")
        self.assertEqual([d["font"] for d in evidence["declared"]], ["Synthetic Sans"], "枚举失败时声明清单仍然可见")
        self.assertEqual(evidence["missing"], [], "枚举失败不误报缺失：是无法确认，不是缺失")
        self.assertTrue(evidence["warning"])

    def test_unresolved_theme_references_stay_unknown(self):
        parts = mp.sample_parts()
        parts["ppt/slides/slide10.xml"] = parts["ppt/slides/slide10.xml"].replace(
            '<a:rPr b="1"><a:latin typeface="Synthetic Sans"/></a:rPr>',
            '<a:rPr b="1"><a:latin typeface="+mn-lt"/></a:rPr>',
        )
        self.pptx = mp.write_package(self.root / "theme.pptx", parts)
        self.tool("fc-list", "print('Synthetic Sans')")
        evidence = self.evidence(pdf=None)
        self.assertTrue(evidence["unresolved"], "主题引用无法解析：按未知记录")
        self.assertTrue(evidence["review"])

    def test_pdf_evidence_with_unembedded_font_requires_review(self):
        self.tool("fc-list", "print('Synthetic Sans')")
        self.tool(
            "pdffonts",
            (
                "print('name                                 type              encoding         emb sub uni object ID')\n"
                "print('------------------------------------ ----------------- ---------------- --- --- --- ---------')\n"
                "print('Synthetic Sans                       TrueType          WinAnsi          no  no  no       5  0')"
            ),
        )
        evidence = self.evidence()
        self.assertEqual(evidence["pdf"]["rows"][0]["name"], "Synthetic Sans")
        self.assertEqual(evidence["pdf"]["rows"][0]["emb"], "no")
        self.assertTrue(evidence["review"], "渲染 PDF 里字体未嵌入：需要人工核查")

    def test_matching_names_never_mark_visual_verified(self):
        self.tool("fc-list", "print('Synthetic Sans')")
        self.tool(
            "pdffonts",
            (
                "print('name                                 type              encoding         emb sub uni object ID')\n"
                "print('------------------------------------ ----------------- ---------------- --- --- --- ---------')\n"
                "print('Synthetic Sans                       TrueType          WinAnsi          yes yes yes      5  0')"
            ),
        )
        self.pptx = self.explicit_font_deck()
        evidence = self.evidence()
        self.assertFalse(evidence["review"], "名称一致且嵌入：字体清单层面不触发核查")
        with (
            mock.patch.object(pp, "render_slides", lambda p, w: [PNG_1PX]),
            mock.patch.object(pp, "font_evidence", lambda p, d: evidence),
        ):
            result = pp.parts(self.pptx)
        self.assertIn("visual", result["meta"]["unverified"], "字体名称一致也不自动标记视觉核验通过")

    def test_missing_pdffonts_keeps_fonts_unverified_even_when_installed_fonts_ok(self):
        self.tool("fc-list", "print('Synthetic Sans')")
        self.pptx = self.explicit_font_deck()
        with (
            mock.patch.dict(os.environ, {"PATH": str(self.bin)}),
            mock.patch.object(pp, "render_slides", lambda p, w: [PNG_1PX]),
        ):
            # 模拟 render_slides 之外仍产生了 PDF（字体核对要查 pdffonts）
            evidence = pp.font_evidence(self.pptx, self.pdf)
        self.assertEqual(evidence["installed"], "ok")
        self.assertTrue(evidence["warning"])
        self.assertTrue(evidence["review"])
        with (
            mock.patch.object(pp, "render_slides", lambda p, w: [PNG_1PX]),
            mock.patch.object(pp, "font_evidence", lambda p, d: evidence),
        ):
            result = pp.parts(self.pptx)
        self.assertEqual(result["meta"]["unverified"], ["visual", "fonts"])


class NotesSupportTests(ControlledRenderMixin, unittest.TestCase):
    """现有提交链路对 PPT 审阅的最小支撑：快照按原字节、diff 按页切分、报告侧文本可读。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-pptx-notes-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        import notes as notes_cli

        self.notes_cli = notes_cli

    def build_review(self) -> tuple[Path, Path]:
        self.controlled(slides=2)
        src = mp.build_sample(self.root / "deck.pptx")
        out = self.root / "rv"
        o, e = io.StringIO(), io.StringIO()
        with redirect_stdout(o), redirect_stderr(e):
            code = build_viewer.main(["--report", str(src), "--out", str(out), "--no-scan-skills", "--locale", "zh-CN"])
        assert code == 0, e.getvalue()
        return src, out

    def test_snapshot_keeps_pptx_bytes(self):
        src, out = self.build_review()
        snap = self.notes_cli._snapshot(out, 1, "base")
        self.assertIsNotNone(snap, "PPTX 报告的快照要成功，不能按文本读炸掉")
        saved = (snap / "report").read_bytes()
        self.assertEqual(saved, src.read_bytes(), "PPTX 按原字节保存进快照")

    def test_load_parts_splits_pptx_by_slide_key(self):
        _src, out = self.build_review()
        source = self.notes_cli._sources(out)
        parts = self.notes_cli._load_parts("report", source["report"])
        self.assertEqual(
            [(k, n) for k, n, _t in parts],
            [("k:s260", 1), ("k:s257", 2)],
            "PPT 报告按幻灯片稳定键切页，不交给 DOCX 渲染器",
        )
        self.assertIn("合成标题", parts[0][2])
        self.assertIn("合成单元格", parts[1][2])

    def test_side_texts_read_pptx_report_pages(self):
        src, _out = self.build_review()
        texts = self.notes_cli.side_texts({"report": src, "script": None})
        self.assertEqual(sorted(texts["报告"]), [1, 2])
        self.assertIn("合成标题", texts["报告"][1])
        self.assertIn("合成单元格", texts["报告"][2])


if __name__ == "__main__":
    unittest.main()
