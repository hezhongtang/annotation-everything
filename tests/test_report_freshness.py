"""#274 用合成材料经公开入口复现改稿、核验与收尾。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")

from tests.test_report_revision import REPORT, SCRIPT, compliant_record, run_check, sha, write_case


class VerificationFlow(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.record = compliant_record()
        self.paths = write_case(self.root, record=self.record)

    def check(self, expected=0):
        self.paths["record"].write_text(json.dumps(self.record), encoding="utf-8")
        code, result, _, _ = run_check(self.paths, locale="zh-CN", argv_extra=["--json"])
        self.assertEqual(code, expected)
        return result

    def test_asset_changes_invalidate_page_or_shared_visual_evidence(self):
        report = REPORT.replace("</head>", '<link rel="stylesheet" href="theme.css"></head>').replace(
            "两件事。", '两件事。<img src="chart.svg">'
        )
        self.paths["report"].write_bytes(report.encode())
        self.record["links"]["sha256"]["report"] = sha(report)
        files = {"theme.css": ".kpi{background:url(bg.svg)}", "bg.svg": "<svg/>", "chart.svg": "<svg/>"}
        for name, data in files.items():
            (self.root / name).write_bytes(data.encode())
        snapshot = self.verify_initial()
        for name in files:
            with self.subTest(asset=name):
                (self.root / name).write_bytes((files[name] + " ").encode())
                result = self.check()
                self.assertFalse(result["verdict"]["deliverable"])
                impact = result["record"]["impact"]
                self.assertNotEqual(impact["current"]["fingerprint"], snapshot["fingerprint"])
                self.assertIn("visual.pages", impact["pending"])
                self.assertCountEqual(impact["pages"], ["next"] if name == "chart.svg" else ["sum", "rev", "next"])
                (self.root / name).write_bytes(files[name].encode())
        self.assertTrue(self.check()["verdict"]["deliverable"])

    def test_pre_asset_snapshot_allows_review_but_requires_visual_recheck(self):
        previous = self.verify_initial()
        for key in ("brief", "assets", "fingerprint"):
            previous.pop(key)
        encoded = json.dumps(previous, sort_keys=True, separators=(",", ":")).encode()
        previous["fingerprint"] = hashlib.sha256(encoded).hexdigest()
        for row in self.record["checks"]:
            row["verifiedFor"] = previous["fingerprint"]
        result = self.check()
        self.assertFalse(result["verdict"]["deliverable"])
        self.assertIn("visual.pages", result["record"]["impact"]["pending"])
        self.assertFalse(self.build()["verification"]["deliverable"])

    def test_changed_brief_or_method_needs_new_checks(self):
        self.verify_initial()
        for field, key, value in [
            ("request", "coreQuestions", ["如何降本"]),
            ("method", "version", "0.9.1"),
        ]:
            original = self.record[field][key]
            self.record[field][key] = value
            result = self.check()
            self.assertFalse(result["verdict"]["requestComplete"])
            self.assertIn("content.requirements", result["record"]["impact"]["pending"])
            self.assertIn("structure.flow", result["record"]["impact"]["pending"])
            self.record[field][key] = original
        self.assertTrue(self.check()["verdict"]["requestComplete"])

    def test_only_verified_inputs_support_delivery(self):
        legacy = self.check()
        self.assertTrue(legacy["verdict"]["draftComplete"])
        self.assertFalse(legacy["verdict"]["deliverable"])
        self.assertEqual(legacy["record"]["impact"]["status"], "unknown")
        self.verify_initial()
        changed = REPORT.replace("+12%", "+15%")
        self.paths["report"].write_bytes(changed.encode())
        stale = self.check(1)
        self.assertFalse(stale["verdict"]["deliverable"])
        self.record["links"]["sha256"]["report"] = sha(changed)
        refreshed = self.check()
        self.assertFalse(refreshed["verdict"]["deliverable"])
        impact = refreshed["record"]["impact"]
        self.assertEqual(impact["pages"], ["sum"])
        self.assertEqual(impact["findings"], [0])
        self.assertIn("visual.pages", impact["pending"])
        self.assertEqual(impact["previous"]["report"], sha(REPORT))
        self.assertEqual(impact["current"]["report"], sha(changed))
        self.assertEqual(impact["current"]["script"], sha(SCRIPT))

    def verify_initial(self):
        snapshot = self.check()["record"]["currentInputs"]
        self.record["verifiedInputs"] = snapshot
        for entry in self.record["checks"]:
            entry["verifiedFor"] = snapshot["fingerprint"]
        self.assertTrue(self.check()["verdict"]["deliverable"])
        return snapshot

    def test_partial_then_complete_source_recheck_and_concurrent_change(self):
        self.verify_initial()
        path = "materials/q3-notes.md"
        material = self.root / path
        updated = material.read_text(encoding="utf-8") + "核对日期修正。"
        material.write_bytes(updated.encode())
        stale = self.check(1)["record"]["impact"]
        self.assertEqual(stale["sources"], [path])
        self.assertEqual(stale["pages"], ["sum"])
        self.assertEqual(stale["findings"], [0])
        self.record["sources"][0]["sha256"] = sha(updated)
        self.record["revision"] = {"basis": "材料补充日期", "pending": [], "rechecked": stale["pending"]}
        result = self.check()
        self.assertFalse(result["verdict"]["deliverable"])
        self.assertEqual(result["record"]["impact"]["rechecked"], [])
        current = result["record"]["currentInputs"]
        original = self.record["verifiedInputs"]
        self.record["verifiedInputs"] = current
        self.assertFalse(self.check()["verdict"]["deliverable"], "只换输入摘要仍没有复验依据")
        self.record["verifiedInputs"] = original

        def recheck(key):
            row = next(entry for entry in self.record["checks"] if entry["id"] == key)
            row["verifiedFor"] = current["fingerprint"]
            row["note"] = "复核第一段与第 1 页，新增核对日期不影响金额和同期口径。"
            row["reviewedPages"] = ["sum"]

        recheck("content.claims")
        partial = self.check()
        self.assertFalse(partial["verdict"]["deliverable"])
        self.assertEqual(partial["record"]["impact"]["rechecked"], ["content.claims"])
        for key in partial["record"]["impact"]["pending"]:
            recheck(key)
        self.assertTrue(self.check()["verdict"]["deliverable"])
        material.write_bytes((updated + "更正。").encode())
        self.assertFalse(self.check(1)["verdict"]["deliverable"])

    def test_calculation_script_missing_and_uncertain_scope(self):
        self.verify_initial()
        finding = self.record["findings"][0]
        finding["calculation"].update(inputs={"a": 200, "b": 224})
        result = self.check()
        self.assertEqual(result["record"]["impact"]["pages"], ["sum"])
        self.assertIn("content.numbers-charts", result["record"]["impact"]["pending"])
        self.assertFalse(result["verdict"]["deliverable"])
        self.paths.pop("script").unlink()
        result = self.check(1)
        self.assertFalse(result["record"]["fresh"])
        self.assertIsNone(result["record"]["currentInputs"]["script"])
        self.assertTrue(result["record"]["impact"]["uncertain"])
        self.assertCountEqual(result["record"]["impact"]["pages"], ["sum", "rev", "next"])

    def build(self):
        import build_viewer

        self.review = self.root / "review"
        return build_viewer.build(
            self.paths["report"],
            self.paths["script"],
            self.review,
            no_scan_skills=True,
            locale="en",
            rebuild=self.review.exists(),
        )

    def test_show_checks_literal_quotes_only_for_notes_being_edited(self):
        from contextlib import redirect_stdout
        import io
        import notes
        import notes_store as store

        self.paths["report"].write_bytes(REPORT.replace("贡献主要增量", "贡献主要增量，贡献同期增幅").encode())
        self.build()
        for side, quote in (("报告", "贡献"), ("报告", "新开 3 家门店"), ("讲稿", "收入同比增长12%")):
            store.add(self.review, {"page": 1, "target": side, "text": "核对", "quote": quote})
        store.handoff_submit(self.review)

        def show(locale):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(notes.main(["show", str(self.review), "--locale", locale]), 0)
            return out.getvalue()

        self.assertNotIn("无法逐字唯一定位", show("zh-CN"))
        store.handoff_claim(self.review)
        store.add(self.review, {"page": 1, "target": "报告", "text": "另一批", "quote": "尚未接收"})
        store.handoff_submit(self.review)
        for locale, warning in (("zh-CN", "无法逐字唯一定位"), ("en", "No unique literal match")):
            text = show(locale)
            self.assertEqual(text.count(warning), 2)
            self.assertIn(warning, text.split("贡献", 1)[1].split("\n- ", 1)[0])
            self.assertIn(warning, text.split("收入同比增长12%", 1)[1].split("\n- ", 1)[0])
        self.assertTrue(all(n["status"] == "open" for n in store.load(self.review)["notes"]))

    def test_finish_with_unavailable_source_retains_progress_and_missing_evidence(self):
        import notes_store as store

        self.verify_initial()
        self.build()
        store.handoff_submit(self.review, "检查另一侧", target="review", full_check=True)
        item = store.handoff_claim(self.review)
        self.paths["script"].unlink()
        done = store.handoff_done(self.review, seq=item["seq"], summary="讲稿缺失，待补验")
        self.assertEqual(done["status"], "drafted")
        check = done["stages"][-1]["verification"]
        self.assertFalse(check["deliverable"])
        self.assertIn("source.missing", check["issues"])
        self.assertEqual(check["fullCheck"]["status"], "not_run")

    def test_rebuild_and_finish_preserve_progress_and_both_originals(self):
        import match
        import notes_store as store

        before = REPORT.replace("贡献主要增量", "贡献主要增量，贡献同期增幅")
        self.paths["report"].write_bytes(before.encode())
        self.record["links"]["sha256"]["report"] = sha(before)
        initial = self.verify_initial()
        self.assertTrue(self.build()["verification"]["deliverable"])
        _, ambiguous = store.add(self.review, {"page": 1, "key": "sum", "text": "改哪处", "quote": "贡献"})
        _, precise = store.add(self.review, {"page": 1, "key": "sum", "text": "修订增量说明", "quote": "新开 3 家门店"})
        store.handoff_submit(self.review, target="review")
        stage = store.handoff_claim(self.review)
        self.assertIsNone(match.unique_span(before, ambiguous["quote"]))
        start, end = match.unique_span(before, precise["quote"])
        updated = before[:start] + "季内新开 3 家门店" + before[end:]
        self.paths["report"].write_bytes(updated.encode())
        store.set_status(
            self.review,
            precise["id"],
            "resolved",
            by="agent",
            seq=stage["seq"],
            resolution="修订报告，讲稿未列门店数，无需改",
        )
        rebuilt = self.build()
        self.assertIn("sum", " ".join(rebuilt["warnings"]))
        self.assertEqual(rebuilt["verification"]["previous"], initial["fingerprint"])
        self.assertEqual(
            self.paths["report"].read_bytes(), before.replace("新开 3 家门店", "季内新开 3 家门店").encode()
        )
        self.assertEqual(self.paths["script"].read_bytes(), SCRIPT.encode())
        done = store.handoff_done(self.review, seq=stage["seq"], summary="仅修订增量说明")
        self.assertEqual(done["status"], "drafted")
        self.assertEqual(done["draftedCount"], 1)
        self.assertEqual(store.load(self.review)["notes"][0]["status"], "open")
        self.assertIn("无需改", store.load(self.review)["notes"][1]["resolution"])
        verification = done["stages"][-1]["verification"]
        self.assertEqual(verification["fullCheck"]["status"], "not_requested")
        self.assertEqual(verification["pages"], ["sum"])
        self.assertFalse(verification["deliverable"])
        self.assertEqual(verification["current"], rebuilt["verification"]["current"])

    def test_full_check_tied_to_scope_stage_and_checked_version(self):
        import notes_store as store

        theme = self.root / "theme.css"
        theme.write_bytes(b".kpi {font-size: 48px}")
        report = REPORT.replace("</head>", '<link rel="stylesheet" href="theme.css"></head>')
        self.paths["report"].write_bytes(report.encode())
        self.record["links"]["sha256"]["report"] = sha(report)
        inputs = self.verify_initial()
        review_id = self.build()["reviewId"]
        for status in ("complete", "partial", "asset", "stale"):
            store.handoff_submit(self.review, "核对口径", full_check=True)
            batch = store.handoff_claim(self.review)
            evidence = {
                "reviewId": review_id,
                "seq": batch["seq"],
                "stage": "draft",
                "fingerprint": inputs["fingerprint"],
                "basis": "逐页核对两侧数字、时间、引用和口径",
                "reportPages": ["sum", "rev", "next"],
                "scriptPages": ["sum", "rev", "next"],
                "pending": [],
            }
            if status == "partial":
                evidence["scriptPages"].pop()
            if status == "asset":
                theme.write_bytes(b".kpi {font-size: 80px}")
                status = "stale"
            elif status == "stale":
                theme.write_bytes(b".kpi {font-size: 48px}")
                self.paths["script"].write_bytes((SCRIPT + "更正").encode())
            done = store.handoff_done(
                self.review, seq=batch["seq"], summary="实际检查范围见记录", full_check_evidence=evidence
            )
            check = done["stages"][-1]["verification"]["fullCheck"]
            self.assertEqual(check["status"], status)
            if status != "complete":
                self.assertTrue(check["pending"])
                self.assertFalse(done["stages"][-1]["verification"]["deliverable"])

    def test_full_check_cannot_claim_unread_scope_as_examined(self):
        import notes_store as store

        snapshot = self.verify_initial()
        review_id = self.build()["reviewId"]
        original = dict(self.record["sources"][0])
        for status in ("unreadable", "partial", "read"):
            with self.subTest(status=status):
                source = dict(original)
                if status != "read":
                    source.update(status=status, reason="扫描附录无法阅读", impact="无关附录", blocking=False)
                    source["coverage"] = "仅正文" if status == "partial" else ""
                self.record["sources"] = [source]
                self.paths["record"].write_text(json.dumps(self.record), encoding="utf-8")
                store.handoff_submit(self.review, "核对全部页面和来源", full_check=True)
                batch = store.handoff_claim(self.review)
                evidence = {
                    "reviewId": review_id,
                    "seq": batch["seq"],
                    "stage": "draft",
                    "fingerprint": snapshot["fingerprint"],
                    "basis": "逐页核对两侧",
                    "reportPages": ["sum", "rev", "next"],
                    "scriptPages": ["sum", "rev", "next"],
                    "pending": [],
                }
                done = store.handoff_done(self.review, seq=batch["seq"], summary="已核对", full_check_evidence=evidence)
                verification = done["stages"][-1]["verification"]
                check = verification["fullCheck"]
                self.assertEqual(check["status"], "complete" if status == "read" else "partial")
                if status != "read":
                    self.assertFalse(verification["deliverable"])
                    self.assertIn(source["path"], check["pending"])

    def test_damaged_record_never_prevents_review_or_gets_rewritten(self):
        self.verify_initial()
        self.build()
        for bad, code in [
            (b"{", "record.broken"),
            (b'{"schema":"future"}', "record.version-unknown"),
            (b'{"schema":"ae-report-record/1"}', "record.field-missing"),
        ]:
            self.paths["record"].write_bytes(bad)
            result = self.build()
            self.assertFalse(result["verification"]["deliverable"])
            self.assertIn(code, " ".join(result["warnings"]))
            self.assertEqual(self.paths["record"].read_bytes(), bad)
        self.paths["record"].unlink()
        self.assertFalse(self.build()["verification"]["deliverable"])
        self.assertFalse(self.paths["record"].exists())

    def test_unresolved_file_mismatched_path_and_duplicate_fields(self):
        self.verify_initial()
        path = "materials/q3-notes.md"
        original = (self.root / path).read_bytes()
        (self.root / path).unlink()
        unverified = self.check()
        source = next(c for c in unverified["checks"] if c["id"] == "record.sources")
        self.assertEqual(source["status"], "not_run")
        self.assertEqual(source["code"], "record.source-unavailable")
        self.assertFalse(unverified["verdict"]["deliverable"])
        (self.root / path).write_bytes(original)
        self.record["links"]["report"] = "renamed.html"
        self.assertFalse(self.check(1)["verdict"]["deliverable"])
        self.record["links"]["report"] = "report.html"
        self.assertTrue(self.check()["verdict"]["deliverable"])
        valid = json.dumps(self.record)
        for duplicate in ['"schema": "other"', '"x": NaN']:
            self.paths["record"].write_text("{" + duplicate + "," + valid[1:], encoding="utf-8")
            code, result, _, _ = run_check(self.paths, locale="en", argv_extra=["--json"])
            self.assertEqual(code, 1)
            self.assertFalse(result["verdict"]["deliverable"])

    def test_done_cli_retains_evidence_and_flags_phase_mismatch(self):
        from contextlib import redirect_stdout
        import io
        import notes
        import notes_store as store

        inputs = self.verify_initial()
        review_id = self.build()["reviewId"]
        store.handoff_submit(self.review, "全量核对", target="review", full_check=True)
        batch = store.handoff_claim(self.review)
        proof = self.review / "proof.json"
        proof.write_text(
            json.dumps(
                {
                    "reviewId": review_id,
                    "seq": batch["seq"],
                    "stage": "review",
                    "fingerprint": inputs["fingerprint"],
                    "basis": "逐页核对",
                    "reportPages": ["sum", "rev", "next"],
                    "scriptPages": ["sum", "rev", "next"],
                    "pending": [],
                }
            ),
            encoding="utf-8",
        )
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(
                notes.main(["done", str(self.review), "--seq", str(batch["seq"]), "--full-check-evidence", str(proof)]),
                0,
            )
            self.assertEqual(notes.main(["batches", str(self.review)]), 0)
        self.assertIn("reviewId/seq/stage", out.getvalue())
        stored = store.handoff_load(self.review)["items"][-1]["stages"][-1]["verification"]
        self.assertEqual(stored["fullCheck"]["status"], "unknown")
        self.assertFalse(stored["deliverable"])
