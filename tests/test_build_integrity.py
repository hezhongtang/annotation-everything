"""生成、重建和核验入口只处理合成报告。"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill/annotation-everything/scripts"))

import build_viewer  # noqa: E402
import notes_store  # noqa: E402
import report_check  # noqa: E402

REPORT = """<section class="page" data-page="1" data-key="alpha"><h2>One</h2></section>
<section class="page" data-page="2" data-key="beta"><h2>Two</h2></section>
"""


class BuildIntegrityTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.base = Path(root.name)
        self.out = self.base / "review"
        self.report = self.base / "source.html"
        self.report.write_text(REPORT, encoding="utf-8")
        self.index = self.out / "index.html"
        self.manifest = self.out / "review.json"

    def build(self, **kw):
        return build_viewer.build(self.report, None, self.out, no_scan_skills=True, locale="en", **kw)

    def pair(self):
        return self.index.read_bytes(), self.manifest.read_bytes()

    def test_failed_publication_keeps_previous_pair_and_retry_has_matching_pages(self):
        original = self.build()
        before = self.pair()
        new_report = REPORT.replace("Two", "Two updated")
        self.report.write_text(new_report, encoding="utf-8")
        replace = os.replace

        def refuse_manifest(src, dst):
            if Path(dst) == self.manifest:
                raise PermissionError("read-only destination")
            return replace(src, dst)

        with patch("os.replace", side_effect=refuse_manifest), self.assertRaises(build_viewer.BuildError):
            self.build(rebuild=True)
        self.assertEqual(self.pair(), before)
        self.build(rebuild=True)
        page, data = self.pair()
        manifest = json.loads(data)
        self.assertEqual(manifest["reviewId"], original["reviewId"])
        self.assertIn(b"Two updated", page)
        embedded, _ = json.JSONDecoder().raw_decode(page.decode().split("const P=", 1)[1])
        for items in (embedded, manifest["pages"]):
            self.assertEqual(
                [(p["n"], p["key"], p["title"]) for p in items], [(1, "alpha", "One"), (2, "beta", "Two updated")]
            )
        self.assertEqual(self.report.read_bytes(), new_report.encode())

    def test_output_cannot_replace_source_or_unrelated_html(self):
        self.out.mkdir()
        self.index.write_text(REPORT, encoding="utf-8")
        for src in [self.report, self.index]:
            with self.assertRaisesRegex(build_viewer.BuildError, "index.html"):
                build_viewer.build(src, None, self.out, no_scan_skills=True, locale="en")
            self.assertEqual(self.index.read_bytes(), REPORT.encode())
            self.assertFalse(self.manifest.exists())

    def test_unrelated_sources_field_does_not_authorize_replacing_both_files(self):
        self.out.mkdir()
        self.index.write_text("Unrelated document", encoding="utf-8")
        for unrelated in ([], {"other": "notes"}, {"report": "unrelated.html"}):
            with self.subTest(sources=unrelated):
                self.manifest.write_text(json.dumps({"sources": unrelated}), encoding="utf-8")
                before = self.pair()
                with self.assertRaises(build_viewer.BuildError):
                    self.build()
                self.assertEqual(before, self.pair())
        legacy = {"reviewId": "a" * 16, "sources": {"report": "../source.html"}}
        self.manifest.write_text(json.dumps(legacy), encoding="utf-8")
        self.assertEqual(self.build(rebuild=True)["reviewId"], legacy["reviewId"])

    def test_invalid_navigation_lists_origins_and_never_repairs_ranges(self):
        link = '<a href="#page-beta" data-range-start="beta" data-range-end="alpha">Backwards</a>'
        broken = REPORT.replace("One", link)
        self.report.write_text(broken, encoding="utf-8")
        result = self.build()
        self.assertEqual(result["sections"], 0)
        warnings = " ".join(result["warnings"])
        for expected in ("#page-beta", "beta..alpha", "alpha", "Page 1"):
            self.assertIn(expected, warnings)
        before = self.pair()
        with self.assertRaises(build_viewer.BuildError):
            self.build(rebuild=True, section_check={})
        self.assertEqual(self.pair(), before)
        for locale, hint in (("zh-CN", "第 1 页"), ("en", "Page 1")):
            checked = report_check.check_report(self.report, locale=locale)
            nav = next(c for c in checked["checks"] if c["id"] == "report.navigation")
            self.assertEqual(nav["status"], "fail")
            for expected in (hint, "#page-beta", "beta..alpha"):
                self.assertIn(expected, nav["detail"])
            self.assertFalse(checked["verdict"]["deliverable"])
        self.assertEqual(self.report.read_bytes(), broken.encode())

    def test_assets_mark_affected_pages_and_protect_root(self):
        inside = self.base / "files"
        inside.mkdir()
        self.report = inside / "source.html"
        (self.base / "outside.png").write_bytes(b"SECRET_IMAGE")
        html = (
            '<link rel="stylesheet" href="missing.css"><style>@font-face{src:url(font.woff2)}</style>'
            + REPORT.replace("Two", '<img src="missing.png"><img src="../outside.png">')
        )
        self.report.write_text(html, encoding="utf-8")
        result = self.build()
        errors = " ".join(result["warnings"])
        for expected in ("Page 2", "missing.png", "outside.png", "missing.css", "font.woff2", "all pages", "delivery"):
            self.assertIn(expected, errors)
        self.assertNotIn(b"U0VDUkVUX0lNQUdF", self.index.read_bytes())

        def assets():
            checked = report_check.check_report(self.report, locale="en")
            return next(c for c in checked["checks"] if c["id"] == "report.assets")

        item = assets()
        self.assertEqual(item["status"], "fail")
        self.assertIn("Page 2", item["detail"])
        self.assertIn("font.woff2", item["detail"])
        self.report.write_text(REPORT.replace("Two", '<img src="present.png">'), encoding="utf-8")
        (inside / "present.png").write_bytes(b"synthetic")
        self.assertEqual(assets()["status"], "pass")

    def test_imported_styles_must_be_packaged_before_delivery(self):
        sheet = self.base / "theme.css"
        demo = """/* @import 'ignored.css'; */ .sample::before { content: "@import 'example.css';" }"""
        link = '<link rel="stylesheet" href="theme.css">'
        for rule in ("@import 'missing.css';", '@IMPORT /* theme */"missing.css";', "@import url(missing.css);"):
            with self.subTest(rule=rule):
                for inline in (False, True):
                    sheet.write_text(rule + demo, encoding="utf-8")
                    head = f"<style>{rule}{demo}</style>" if inline else link
                    self.report.write_text(head + REPORT, encoding="utf-8")
                    warnings = " ".join(self.build()["warnings"])
                    self.assertIn("missing.css", warnings)
                    self.assertNotIn("ignored.css", warnings)
                    self.assertNotIn("example.css", warnings)
                    result = report_check.check_report(self.report, locale="zh-CN")
                    assets = next(row for row in result["checks"] if row["id"] == "report.assets")
                    self.assertEqual(assets["status"], "fail")
                    self.assertIn("@import", assets["detail"])
                    self.assertFalse(result["verdict"]["programPassed"])
        sheet.write_text(demo + ".page { background: white; }", encoding="utf-8")
        self.report.write_text(link + REPORT, encoding="utf-8")
        self.assertFalse(self.build(rebuild=True)["warnings"])
        self.assertTrue(report_check.check_report(self.report)["verdict"]["programPassed"])

    def test_untrusted_notes_require_confirmation_without_moving_other_notes(self):
        unstable = REPORT.replace(' data-key="alpha"', "")
        self.report.write_text(unstable, encoding="utf-8")
        self.build()
        _, note = notes_store.add(self.out, {"page": 1, "text": "Needs confirmation"})
        notes_store.add(self.out, {"page": 2, "key": "beta", "text": "Safe"})
        self.build(rebuild=True)
        self.assertFalse(notes_store.load(self.out)["notes"][0].get("orphan"))
        self.report.write_text(unstable.replace("One", "New"), encoding="utf-8")
        for _ in range(2):
            result = self.build(rebuild=True)
            self.assertEqual([n["id"] for n in result["remap"]["orphans"]], [note["id"]])
            self.assertIn(note["id"], " ".join(result["warnings"]))
            uncertain, safe = notes_store.load(self.out)["notes"]
            self.assertTrue(uncertain["orphan"])
            self.assertEqual(uncertain["page"], 1)
            self.assertFalse(safe.get("orphan"))
        notes_store.update(self.out, note["id"], {"page": 2, "key": "beta", "orphan": False})
        self.assertFalse(self.build(rebuild=True)["remap"]["orphans"])

    def test_unchanged_pages_without_stable_keys_still_check_the_saved_key(self):
        html = REPORT.replace('data-key="alpha"', 'id="page-first"').replace(' data-key="beta"', "")
        self.report.write_text(html, encoding="utf-8")
        self.build()
        _, same = notes_store.add(self.out, {"page": 1, "key": "first", "text": "Same content and id"})
        _, other = notes_store.add(self.out, {"page": 2, "key": "p1", "text": "Wrong page"})
        result = self.build(rebuild=True)
        self.assertEqual([row["id"] for row in result["remap"]["orphans"]], [other["id"]])
        notes = {row["id"]: row for row in notes_store.load(self.out)["notes"]}
        self.assertFalse(notes[same["id"]].get("orphan"))
        self.assertTrue(notes[other["id"]]["orphan"])
        self.assertEqual((notes[other["id"]]["page"], notes[other["id"]]["key"]), (2, "p1"))
        self.report.write_text(html.replace("One", "Edited"), encoding="utf-8")
        self.assertEqual(len(self.build(rebuild=True)["remap"]["orphans"]), 2)

    def test_saved_positional_key_conflicting_with_stable_old_page_requires_confirmation(self):
        self.build()
        _, derived = notes_store.add(self.out, {"page": 1, "key": "p1", "text": "Uncertain"})
        notes_store.add(self.out, {"page": 1, "key": "alpha", "text": "Reliable"})
        swapped = REPORT.replace('data-key="alpha"', 'data-key="beta"', 1).replace(
            'data-page="2" data-key="beta"', 'data-page="2" data-key="alpha"'
        )
        self.report.write_text(swapped, encoding="utf-8")
        for _ in range(2):
            result = self.build(rebuild=True)
            self.assertEqual([row["id"] for row in result["remap"]["orphans"]], [derived["id"]])
            self.assertIn(derived["id"], " ".join(result["warnings"]))
            uncertain, safe = notes_store.load(self.out)["notes"]
            self.assertTrue(uncertain["orphan"])
            self.assertEqual((uncertain["page"], uncertain["key"]), (1, "p1"))
            self.assertFalse(safe.get("orphan"))
            self.assertEqual((safe["page"], safe["key"]), (2, "alpha"))

    def test_broken_template_does_not_publish_and_identical_rebuild_keeps_bytes(self):
        self.build()
        before = self.pair()
        faulty_template = self.base / "template.html"
        template = build_viewer.TEMPLATE.read_text(encoding="utf-8")
        faulty_template.write_text(
            template.replace("P=__PAGES__, S=__SECTIONS__", "P=__SECTIONS__, S=__PAGES__"), encoding="utf-8"
        )
        with (
            patch.object(build_viewer, "TEMPLATE", faulty_template),
            self.assertRaisesRegex(build_viewer.BuildError, "PAGES"),
        ):
            self.build(rebuild=True)
        self.assertEqual(before, self.pair())
        self.build(rebuild=True)
        self.assertEqual(before, self.pair())

    def test_utf8_corruption_is_not_silently_replaced(self):
        self.build()
        before = self.pair()
        self.report.write_bytes(REPORT.encode() + b"\xff")
        with self.assertRaises(build_viewer.BuildError):
            self.build(rebuild=True)
        self.assertFalse(report_check.check_report(self.report)["verdict"]["draftComplete"])
        self.assertEqual(before, self.pair())

    def test_asset_checks_ignore_inactive_examples_and_catch_unquoted_paths(self):
        text = """<!-- <img src="ignored.png"> --><script>let src="ignored.jpg";</script>
        <style>/* background:url(ignore.woff) */</style><p>Example src="not-an-image.png"</p>
        <img src=missing.png>"""
        self.report.write_text(REPORT.replace("Two", text), encoding="utf-8")
        result = self.build()
        warnings = " ".join(result["warnings"])
        self.assertIn("missing.png", warnings)
        self.assertNotIn("ignore", warnings)
        self.assertNotIn("not-an-image", warnings)
