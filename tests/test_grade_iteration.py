"""只对合成的评测输出运行判分入口，不启动技能评测或桌面宿主。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class GradeIterationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.iteration = Path(temp.name)
        self.case = self.iteration / "apply-notes-and-resolve"
        self.run_dir = self.case / "with_skill"
        self.output = self.run_dir / "outputs"
        self.output.mkdir(parents=True)
        self.auto = 'report.html 第 3 页（data-page="3"）的 KPI 大字改为含「同比」的写法（如「同比 +12%」）'
        self.manual = "核对讲稿与报告的对应关系"
        self.save(self.case / "eval_metadata.json", {"assertions": [self.auto, self.manual]})

    @staticmethod
    def save(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def grade(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "grade_iteration.py"), str(self.iteration)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads((self.run_dir / "grading.json").read_text(encoding="utf-8"))

    def test_automatic_result_and_manual_gap_are_separate(self):
        self.save(self.run_dir / "execution.json", {"status": "executed", "evidence": "合成运行 A"})
        report = self.output / "report.html"
        report.write_text('<section data-page="3"><b class="kpi">12%</b></section>', encoding="utf-8")
        result = self.grade()
        self.assertEqual(result["summary"]["failed"], 1)
        self.assertEqual(result["summary"]["pending"], 1)
        self.assertEqual(result["execution"]["status"], "executed")
        report.write_text('<section data-page="3"><b class="kpi">同比 +12%</b></section>', encoding="utf-8")
        self.save(self.run_dir / "manual.json", {self.manual: {"passed": "false", "evidence": "无效判分"}})
        result = self.grade()
        automatic, pending = result["expectations"]
        self.assertEqual(automatic["method"], "auto")
        self.assertTrue(automatic["passed"])
        self.assertEqual(pending["status"], "pending")
        self.assertFalse(pending["passed"])
        self.save(self.run_dir / "manual.json", {self.manual: {"passed": True, "evidence": "已逐页核对合成样例"}})
        result = self.grade()
        self.assertEqual(result["summary"]["passed"], 2)
        self.assertEqual(result["expectations"][1]["method"], "manual")

    def test_skipped_or_unavailable_runs_cannot_reuse_previous_scores(self):
        self.save(self.run_dir / "manual.json", {self.manual: {"passed": True, "evidence": "上一轮评语"}})
        missing = self.grade()
        self.assertEqual(missing["execution"]["status"], "not_run")
        self.assertEqual(missing["summary"]["not_run"], 2)
        (self.output / "old.txt").write_text("上一轮输出", encoding="utf-8")
        self.assertEqual(self.grade()["execution"]["status"], "outputs_only")
        evidence = self.run_dir / "execution.json"
        for status in ("not_run", "unavailable"):
            with self.subTest(status=status):
                self.save(evidence, {"status": status, "evidence": "本轮无桌面宿主"})
                result = self.grade()
                self.assertEqual(result["summary"][status], 2)
                self.assertEqual(result["summary"]["failed"], 0)
                self.assertEqual(result["summary"]["passed"], 0)
        self.save(evidence, {"status": "executed", "evidence": " "})
        self.assertEqual(self.grade()["execution"]["status"], "unavailable")

    def test_missing_outputs_and_reordered_assertions_do_not_get_automatic_credit(self):
        self.save(self.case / "eval_metadata.json", {"assertions": [self.manual, self.auto]})
        report = self.output / "report.html"
        report.write_text('<section data-page="3"><b class="kpi">同比 +12%</b></section>', encoding="utf-8")
        result = self.grade()
        self.assertEqual(result["expectations"][0]["status"], "pending")
        self.assertEqual(result["expectations"][1]["method"], "auto")
        self.save(self.run_dir / "execution.json", {"status": "executed", "evidence": "合成运行 B"})
        self.output.rename(self.case / "old-artifacts")
        result = self.grade()
        self.assertEqual(result["summary"]["unavailable"], 2)
        self.assertEqual(result["execution"]["status"], "executed")

    def test_visual_evidence_unavailable_does_not_pass_even_with_a_stale_verdict(self):
        assertion = "逐页看图，复核预置溢出"
        self.case.rename(self.iteration / "verify-structure-and-visual")
        self.run_dir = self.iteration / "verify-structure-and-visual" / "with_skill"
        self.save(self.run_dir.parent / "eval_metadata.json", {"assertions": [assertion]})
        self.save(self.run_dir / "outputs" / "report-record.json", {"draftComplete": True})
        self.save(self.run_dir / "execution.json", {"status": "executed", "evidence": "合成运行 C"})
        self.save(
            self.run_dir / "manual.json",
            {assertion: {"status": "unavailable", "passed": True, "evidence": "无渲染环境"}},
        )
        result = self.grade()
        self.assertEqual(result["summary"]["unavailable"], 1)
        self.assertFalse(result["expectations"][0]["passed"])
