"""合成多事项审阅的板块交付检查与重建兼容性。"""

import json
import os
import shlex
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

    def write_report(self, *names, pages=3, keys=None):
        links = "".join(
            f'<a data-range-start="item{i}" data-range-end="item{i}"><span class="toc-label">{name}</span></a>'
            for i, name in enumerate(names, 1)
        )
        if keys is None:
            keys = [f"item{i}" for i in range(1, pages + 1)]
        items = "".join(
            f'<section class="page" data-page="{i}" data-key="{key}"><h1>Item {key}</h1></section>'
            for i, key in enumerate(keys, 1)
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
        self.stderr = result.stderr
        if fails:
            self.assertNotIn("wrote ", result.stdout)
            return result.stderr
        manifest = json.loads((self.out / "review.json").read_text(encoding="utf-8"))
        html = (self.out / "index.html").read_text(encoding="utf-8")
        embedded, _ = json.JSONDecoder().raw_decode(html.split(", S=", 1)[1])
        self.assertEqual(embedded, manifest["sections"])
        return manifest

    def built_files(self):
        return {f: (self.out / f).read_bytes() for f in ("index.html", "review.json")}

    def test_reused_ranges_warn_about_newly_uncovered_pages_without_changing_ranges(self):
        self.write_report(keys=["a1", "b1", "b2"])
        before = self.build("--sections", "甲:1,乙:2-3")
        self.write_report(keys=["a1", "a2", "b1", "b2", "b3"])
        after = self.build(rebuild=True)
        self.assertIn("警告：板块范围可能已过期", self.stderr)
        self.assertIn("第 4 页“Item b2”", self.stderr)
        self.assertIn("第 5 页“Item b3”", self.stderr)
        self.assertRegex(self.stderr, r"""--sections ['"]?甲:1,乙:2-3['"]?""")
        self.assertEqual(after["sections"], before["sections"])
        self.assertEqual([p["section"] for p in after["pages"]], ["甲", "乙", "乙", "", ""])

    def test_displayed_ranges_can_be_passed_back_when_the_first_name_starts_with_a_dash(self):
        self.build("--sections=-Intro:1,Body:2-3")
        self.write_report(pages=4)
        detail = self.build("--require-sections", rebuild=True, fails=True)
        options = shlex.split(detail.splitlines()[-1])
        fixed = self.build(*options, rebuild=True)
        self.assertEqual(fixed["build"]["sections"], "-Intro:1,Body:2-3")
        self.assertNotIn("过期", self.stderr)

    def test_every_section_check_rejects_stale_ranges_before_writing(self):
        before = self.build("--sections", "First:1,Second:2-3")
        old = self.built_files()
        self.write_report(pages=4)
        for args in (
            ("--require-sections",),
            ("--expect-section", "First", "--expect-section", "Second"),
            ("--expect-section-count", "2"),
        ):
            with self.subTest(args=args):
                detail = self.build(*args, "--locale", "en", rebuild=True, fails=True)
                self.assertIn("Section ranges may be out of date", detail)
                self.assertIn("Page 4 “Item item4”", detail)
                self.assertRegex(detail, r"""--sections ['"]?First:1,Second:2-3['"]?""")
                self.assertEqual(self.built_files(), old)
        fixed = self.build("--sections", "First:1,Second:2-4", "--require-sections", rebuild=True)
        self.assertNotIn("过期", self.stderr)
        self.assertEqual(fixed["reviewId"], before["reviewId"])
        self.assertEqual(fixed["pages"][-1]["section"], "Second")

    def test_stable_boundaries_change_even_within_one_section(self):
        self.write_report(keys=["cover", "start", "middle", "end"])
        self.build("--sections", "正文:2-4", "--require-sections")
        self.assertNotIn("过期", self.stderr)
        self.build(rebuild=True)
        self.assertNotIn("过期", self.stderr)
        self.write_report(keys=["cover", "end", "middle", "start"])
        detail = self.build(rebuild=True, fails=True)
        self.assertIn("“正文”的起始页", detail)
        self.assertIn("“正文”的结束页", detail)
        self.assertIn("Item start", detail)
        self.assertIn("Item end", detail)
        self.assertNotIn("Item cover", detail)
        self.assertNotIn("Item middle", detail)
        self.build("--sections", "正文:2-4", rebuild=True)
        self.assertNotIn("过期", self.stderr)

    def test_stable_boundary_can_be_tracked_when_swapped_with_an_unkeyed_page(self):
        self.write_report(keys=["a", "", "c"])
        self.build("--sections", "正文:1-3", "--require-sections")
        old = self.built_files()
        self.write_report(keys=["", "a", "c"])
        detail = self.build(rebuild=True, fails=True)
        self.assertIn("“正文”的起始页", detail)
        self.assertIn("Item a", detail)
        self.assertEqual(self.built_files(), old)

    def test_missing_section_endpoint_is_reported_even_when_page_count_is_unchanged(self):
        self.write_report(keys=["cover", "first", "last"])
        original = self.report.read_text(encoding="utf-8").replace('data-page="3"', 'data-page="4"')
        self.report.write_text(original, encoding="utf-8")
        self.build("--sections", "正文:2-4")
        changed = original.replace('data-page="2"', 'data-page="3"').replace("first", "new")
        self.report.write_text(changed, encoding="utf-8")
        old = self.built_files()
        detail = self.build("--require-sections", rebuild=True, fails=True)
        self.assertIn("正文:2-4", detail)
        self.assertIn("Item first", detail)
        self.assertEqual(self.built_files(), old)
        self.build(rebuild=True)
        self.assertIn("板块范围可能已过期", self.stderr)
        self.assertIn("Item first", self.stderr)

    def test_stable_pages_can_switch_sections_without_moving_boundaries(self):
        self.write_report(keys=["a1", "a2", "a3", "b1", "b2", "b3"])
        self.build("--sections", "甲:1-3,乙:4-6")
        self.write_report(keys=["a1", "b2", "a3", "b1", "a2", "b3"])
        self.build(rebuild=True)
        self.assertRegex(self.stderr, "第 2 页“Item b2”.*“乙”.*“甲”")
        self.assertRegex(self.stderr, "第 5 页“Item a2”.*“甲”.*“乙”")
        self.assertNotIn("起始页", self.stderr)
        self.assertNotIn("结束页", self.stderr)

    def test_moves_between_sections_with_the_same_name_show_the_ranges(self):
        self.write_report(keys=["a1", "a2", "a3", "b1", "b2", "b3"])
        self.build("--sections", "正文:1-3,正文:4-6", "--require-sections")
        old = self.built_files()
        self.write_report(keys=["a1", "b2", "a3", "b1", "a2", "b3"])
        detail = self.build(rebuild=True, fails=True)
        self.assertRegex(detail, "第 2 页“Item b2”.*正文.*4–6.*正文.*1–3")
        self.assertRegex(detail, "第 5 页“Item a2”.*正文.*1–3.*正文.*4–6")
        self.assertEqual(self.built_files(), old)

    def test_unstable_keys_only_check_page_count_and_new_gaps(self):
        self.write_report(keys=["p1", "p2", "p3"])
        self.build("--sections", "A:1,B:2")
        self.write_report(keys=["p2", "p1", "p3"])
        self.build(rebuild=True)
        self.assertNotIn("板块范围", self.stderr)
        self.write_report(keys=["p2", "p1"])
        self.build(rebuild=True)
        self.assertIn("页数从 3 变为 2", self.stderr)
        self.assertNotIn("起始页", self.stderr)
        self.write_report(keys=["p1", "p2", "p3"])
        detail = self.build("--require-sections", rebuild=True, fails=True)
        self.assertIn("页数从 2 变为 3", detail)
        self.assertIn("第 3 页“Item p3”", detail)
        self.assertNotIn("归属", detail)

    def test_duplicate_keys_fail_before_section_inference_and_preserve_old_pair(self):
        self.build("--sections", "甲:1,乙:2-3", "--require-sections")
        old = self.built_files()
        self.write_report(keys=["same", "same", "last"])
        for locale, hint in (("zh-CN", "重复"), ("en", "Duplicate")):
            detail = self.build("--locale", locale, "--lenient", rebuild=True, fails=True)
            self.assertIn(hint, detail)
            self.assertIn("same", detail)
            self.assertIn("1, 2", detail)
            self.assertIn("data-key", detail)
            self.assertNotIn("板块范围", detail)
            self.assertEqual(self.built_files(), old)

    def test_a_new_gap_can_replace_an_intentional_gap_at_the_same_page_number(self):
        self.write_report(keys=["cover", "body", "end"])
        self.build("--sections", "正文:2-3")
        self.write_report(keys=["new", "body", "end", "cover"])
        self.build(rebuild=True)
        self.assertIn("第 1 页“Item new”", self.stderr)
        self.assertNotIn("Item cover", self.stderr)

    def test_unkeyed_new_cover_is_reported_when_the_old_cover_has_moved(self):
        self.write_report(keys=["cover", "body"])
        self.build("--sections", "正文:2")
        self.write_report(keys=["new", "body", "cover"])
        html = self.report.read_text(encoding="utf-8").replace(' data-key="new"', "")
        self.report.write_text(html, encoding="utf-8")
        self.build(rebuild=True)
        self.assertIn("第 1 页“Item new”", self.stderr)
        self.assertNotIn("Item cover", self.stderr)

    def test_disabling_navigation_does_not_treat_every_page_as_moved_when_reenabled(self):
        self.build("--sections", "甲:1,乙:2-3", "--require-sections")
        self.write_report(pages=4)
        disabled = self.build("--no-sections", rebuild=True)
        self.assertNotIn("板块范围", self.stderr)
        self.assertEqual(disabled["sections"], [])
        self.assertNotIn("sectionCheck", disabled["build"])
        enabled = self.build("--require-sections", rebuild=True)
        self.assertEqual(enabled["sections"], [["甲", 1, 1], ["乙", 2, 3]])
        self.assertNotIn("板块范围", self.stderr)

    def test_explicit_ranges_take_precedence_over_saved_disabled_navigation(self):
        self.build("--no-sections")
        self.write_report(pages=4)
        rebuilt = self.build("--sections", "正文:2-4", rebuild=True)
        self.assertEqual(rebuilt["sections"], [["正文", 2, 4]])
        self.assertNotIn("板块范围", self.stderr)

    def test_rechecking_saved_ranges_after_disabling_still_detects_new_pages(self):
        self.build("--sections", "甲:1,乙:2-3")
        self.build("--no-sections", rebuild=True)
        old = self.built_files()
        self.write_report(pages=4)
        detail = self.build("--require-sections", rebuild=True, fails=True)
        self.assertIn("第 4 页“Item item4”", detail)
        self.assertNotIn("归属", detail)
        self.assertEqual(self.built_files(), old)

    def test_legacy_manifests_skip_comparisons_without_the_required_fields(self):
        self.write_report(keys=["a1", "a2", "a3", "b1", "b2", "b3"])
        before = self.build("--sections", "甲:1-3,乙:4-6", "--require-sections")
        path = self.out / "review.json"
        for field, keys in (
            ("key", ["b1", "a2", "a3", "a1", "b2", "b3"]),
            ("stable", ["b1", "a2", "a3", "a1", "b2", "b3"]),
            ("section", ["a1", "b2", "a3", "b1", "a2", "b3"]),
            ("pages", ["a1", "a2", "a3", "b1", "b2", "b3", "b4"]),
        ):
            with self.subTest(missing=field):
                legacy = dict(before)
                if field == "pages":
                    del legacy[field]
                else:
                    legacy["pages"] = [{k: v for k, v in p.items() if k != field} for p in before["pages"]]
                path.write_text(json.dumps(legacy), encoding="utf-8")
                self.write_report(keys=keys)
                self.build(rebuild=True)
                self.assertNotIn("过期", self.stderr)

    def test_incomplete_old_page_records_do_not_create_false_cover_changes(self):
        before = self.build("--sections", "正文:2-3", "--require-sections")
        path = self.out / "review.json"
        for cover in (None, {}, {"n": 1, "key": ["old"]}):
            with self.subTest(cover=cover):
                before["pages"][0] = cover
                path.write_text(json.dumps(before), encoding="utf-8")
                self.build(rebuild=True)
                self.assertNotIn("板块范围", self.stderr)

    def test_inferred_sections_follow_html_links_after_reordering_and_growth(self):
        self.write_report("甲", "乙")
        self.build("--require-sections")
        self.write_report("甲", "乙", keys=["item2", "item3", "item1", "item4"])
        rebuilt = self.build(rebuild=True)
        self.assertEqual(rebuilt["sections"], [["乙", 1, 1], ["甲", 3, 3]])
        self.assertNotIn("过期", self.stderr)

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
        old = self.built_files()
        self.write_report("甲", "乙")
        detail = self.build("--lenient", rebuild=True, fails=True)
        for value in ("3 个板块", "2 个", "经营", "交付", "排期", "甲", "乙"):
            self.assertIn(value, detail)
        self.assertEqual(self.built_files(), old)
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
