"""合成多事项审阅的板块交付检查与重建兼容性。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[1] / "skill/annotation-everything/scripts/build_viewer.py"


class SectionRequirementsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "review"
        self.report = self.root / "synthetic.html"
        self.write_report()

    def write_report(self, *names, pages=3):
        links = "".join(
            f'<a data-range-start="item{i}" data-range-end="item{i}"><span class="toc-label">{name}</span></a>'
            for i, name in enumerate(names, 1)
        )
        items = "".join(
            f'<section class="page" data-page="{i}" data-key="item{i}"><h1>Item {i}</h1></section>'
            for i in range(1, pages + 1)
        )
        self.report.write_text(f"<html><body>{links}{items}</body></html>", encoding="utf-8")

    def build(self, *args, rebuild=False, fails=False):
        inputs = ["--rebuild", self.out] if rebuild else ["--report", self.report, "--out", self.out]
        env = {**os.environ, "AE_HOME": str(self.root / "ledger"), "AE_LOCALE": "zh-CN"}
        result = subprocess.run(
            [sys.executable, str(BUILDER), *inputs, "--no-scan-skills", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=30,
        )
        self.assertEqual(result.returncode == 0, not fails, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        if fails:
            self.assertNotIn("wrote ", result.stdout)
            return result.stderr
        manifest = json.loads((self.out / "review.json").read_text(encoding="utf-8"))
        html = (self.out / "index.html").read_text(encoding="utf-8")
        embedded, _ = json.JSONDecoder().raw_decode(html.split(", S=", 1)[1])
        self.assertEqual(embedded, manifest["sections"])
        return manifest

    def test_missing_sections_fail_before_writing_and_explicit_ranges_fix_them(self):
        detail = self.build("--require-sections", fails=True)
        self.assertIn("data-range-start", detail)
        self.assertIn("--sections", detail)
        self.assertFalse((self.out / "index.html").exists())
        manifest = self.build("--require-sections", "--sections", "经营:1-2,交付:3")
        self.assertEqual([p["section"] for p in manifest["pages"]], ["经营", "经营", "交付"])
        self.assertEqual(self.build(rebuild=True)["sections"], manifest["sections"])

    def test_inferred_names_and_count_survive_rebuild_and_report_every_difference(self):
        self.write_report("经营", "交付", "排期")
        args = ["--expect-section-count", "3"]
        for name in ("经营", "交付", "排期"):
            args.extend(["--expect-section", name])
        before = self.build(*args)
        self.assertEqual(before["build"]["sectionCheck"], {"names": ["经营", "交付", "排期"], "count": 3})
        old = {f: (self.out / f).read_bytes() for f in ("index.html", "review.json")}
        self.write_report("甲", "乙")
        detail = self.build("--lenient", rebuild=True, fails=True)
        for value in ("3 个板块", "2 个", "经营", "交付", "排期", "甲", "乙"):
            self.assertIn(value, detail)
        for f, content in old.items():
            self.assertEqual((self.out / f).read_bytes(), content)
        fixed = self.build("--sections", "经营:1,交付:2,排期:3", rebuild=True)
        self.assertEqual(fixed["reviewId"], before["reviewId"])
        self.assertEqual(fixed["sections"], before["sections"])

    def test_rebuild_can_declare_a_check_or_explicitly_disable_navigation(self):
        self.assertEqual(self.build()["sections"], [])
        self.assertIn("--sections", self.build("--require-sections", rebuild=True, fails=True))
        self.write_report("One", "Two")
        self.build("--expect-section-count", "2", rebuild=True)
        self.write_report()
        self.assertIn("Expected 2", self.build("--locale", "en", rebuild=True, fails=True))
        disabled = self.build("--no-sections", rebuild=True)
        self.assertNotIn("sectionCheck", disabled["build"])
        self.write_report("One")
        self.assertEqual(self.build(rebuild=True)["sections"], [])

    def test_empty_locale_preview_cannot_clear_checks_when_the_manifest_becomes_available(self):
        self.write_report("First", "Second")
        self.build("--expect-section", "First", "--expect-section", "Second")
        old = (self.out / "review.json").read_bytes()
        self.write_report("Changed", "Second")
        # 模拟命令行预读语言时卷还未挂载，进入审阅操作锁后可读取正式清单。
        code = """
import build_viewer
import ledger
import sys
read = ledger.read_manifest
def missing_once(*args, **kwargs):
    ledger.read_manifest = read
    return {}
ledger.read_manifest = missing_once
try:
    build_viewer.main(sys.argv[1:])
except build_viewer.BuildError as exc:
    print(exc)
    raise SystemExit(1)
"""
        for args in (["--rebuild", self.out], ["--report", self.report, "--out", self.out]):
            with self.subTest(entry=args[0]):
                result = subprocess.run(
                    [sys.executable, "-c", code, *args, "--expect-section-count", "2", "--no-scan-skills"],
                    cwd=BUILDER.parent,
                    env={**os.environ, "AE_HOME": str(self.root / "ledger")},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("First", result.stdout)
                self.assertIn("Changed", result.stdout)
                self.assertEqual((self.out / "review.json").read_bytes(), old)

    def test_legacy_single_page_and_invalid_declarations(self):
        self.write_report(pages=1)
        self.assertNotIn("sectionCheck", self.build()["build"])
        self.assertEqual(self.build(rebuild=True)["sections"], [])
        for args in (
            ("--expect-section-count", "0"),
            ("--expect-section", "  "),
            ("--no-sections", "--require-sections"),
        ):
            with self.subTest(args=args):
                self.build(*args, rebuild=True, fails=True)
        self.assertIn("范围", self.build("--require-sections", "--sections", "One:1-4", rebuild=True, fails=True))

    def test_names_alone_check_order_and_extras(self):
        self.write_report("First", "Second")
        detail = self.build("--expect-section", "Second", "--locale", "en", fails=True)
        self.assertIn("First", detail)
        self.assertIn("Unexpected section 2", detail)
        self.build("--expect-section", "First", "--expect-section", "Second")
        self.write_report("Second", "First")
        self.build(rebuild=True, fails=True)
