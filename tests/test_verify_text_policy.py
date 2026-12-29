"""D04 / C15。所有缺陷和清理批次只在合成的 Git 副本上产生。"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import verify_text
from tests.synthetic_git import init_synthetic_git


class TextPolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git = init_synthetic_git(self, self.root)
        self.source = self.root / "doc.md"
        self.source.write_bytes(b"old")
        self.git("add", "doc.md")
        self.git("commit", "-qm", "initial")
        self.baseline = self.root / "baseline.json"
        self.baseline.write_bytes(json.dumps(self.scan()).encode())
        self.digest = hashlib.sha256(self.baseline.read_bytes()).hexdigest()

    def scan(self):
        return verify_text.scan(self.root, specialists=False)

    def test_known_v1_fingerprint_stays_compatible_with_inventory(self):
        issue = next(i for i in self.scan()["issues"] if i["rule"] == "text.final-newline")
        self.assertEqual(issue["fingerprint"], "8512510d22346b8a1277f22d084ced8182efdcf192c05bc4e430ca8386e49a12")

    def test_line_move_and_same_count_replacement(self):
        from verify_text_policy import Rule, assess

        rule = Rule("text.final-newline", "text", "1", self.digest)
        self.source.write_bytes(b"first\nold")
        moved = assess(self.scan(), self.baseline, rule)
        self.assertEqual(len(moved["historical"]), 1)
        self.assertEqual(moved["new"], [])
        self.source.write_bytes(b"first\nnew")
        replaced = assess(self.scan(), self.baseline, rule)
        self.assertEqual(replaced["status"], "trial")
        self.assertEqual(len(replaced["new"]), 1)
        self.assertEqual(len(replaced["resolved"]), 1)
        self.assertNotEqual(replaced["new"], replaced["resolved"])
        self.assertEqual(hashlib.sha256(self.baseline.read_bytes()).hexdigest(), self.digest)

    def test_approved_cleanup_retirement_and_recurrence(self):
        from dataclasses import replace
        from verify_text_policy import Rule, assess

        evidence = {
            "defect": "合成末尾缺 LF",
            "bad": "doc.md",
            "good": "补 LF",
            "boundary": "空文件",
            "review": "无误报，保留反例原文",
            "fix": "只补文件末尾 LF",
            "first_seconds": 0.01,
            "seconds": 0.03,
        }
        rule = Rule("text.final-newline", "text", "1", self.digest, stage="new", evidence=evidence)
        self.assertEqual(assess(self.scan(), self.baseline, rule)["status"], "passed")
        self.source.write_bytes(b"other")
        self.assertEqual(assess(self.scan(), self.baseline, rule)["status"], "failed")
        self.source.write_bytes(b"old\n")
        cleaned = assess(self.scan(), self.baseline, rule)
        self.assertEqual(cleaned["status"], "retire")
        self.assertEqual(len(cleaned["resolved"]), 1)
        full = replace(rule, stage="full", retired=tuple(cleaned["resolved"]))
        self.assertEqual(assess(self.scan(), self.baseline, full)["status"], "passed")
        self.source.write_bytes(b"old")
        for stage in ("new", "full"):
            result = assess(self.scan(), self.baseline, replace(full, stage=stage))
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["recurring"], cleaned["resolved"])
            self.assertEqual(result["historical"], [])
        self.assertEqual(assess(self.scan(), self.baseline, replace(full, stage="trial"))["status"], "trial")
        self.assertEqual(assess(self.scan(), self.baseline, replace(full, evidence={}))["stage"], "trial")

    def test_later_basic_defects_in_the_same_file_block_an_approved_rule(self):
        from verify_text_policy import Rule, gate

        evidence = dict(
            defect="新增冲突",
            bad="双处",
            good="单处存量",
            boundary="移行",
            review="已核实",
            fix="消除新增",
            first_seconds=0,
            seconds=1,
        )
        for name, defect in (("conflict", b"<<<<<<< current"), ("control", b"\x00"), ("eol", b"\r")):
            with self.subTest(name=name):
                self.source.write_bytes(defect + b"\n")
                self.baseline.write_bytes(json.dumps(self.scan()).encode())
                digest = hashlib.sha256(self.baseline.read_bytes()).hexdigest()
                rule = Rule("text." + name, "text", "1", digest, stage="new", evidence=evidence)
                self.source.write_bytes(defect + b"\nplain\n" + defect + b"\n")
                report = self.scan()
                result = gate(report, self.baseline, [rule])
                self.assertEqual(result["exit_code"], 1)
                self.assertEqual([row["line"] for row in report["issues"]], [1, 3])
                self.assertEqual(len(result["decisions"][0]["new"]), 1)
                self.source.write_bytes(b"plain\n" + defect + b"\n")
                self.assertEqual(gate(self.scan(), self.baseline, [rule])["exit_code"], 0)

    def test_multiplicities_and_independent_versions(self):
        from verify_text_policy import Rule, assess

        bad = self.root / "data.jsonl"
        bad.write_bytes(b"invalid\n")
        self.git("add", "data.jsonl")
        self.baseline.write_bytes(json.dumps(self.scan()).encode())
        rule = Rule("json.parse", "text", "1", hashlib.sha256(self.baseline.read_bytes()).hexdigest(), kind="jsonl")
        bad.write_bytes(b"{}\ninvalid\ninvalid\n")
        report = self.scan()
        report["tools"]["verify_text_web"] = "2"
        report["complete"] = False
        report["steps"].append({"tool": "verify_text_web", "blocked": 1, "files": 0})
        delta = assess(report, self.baseline, rule)
        self.assertEqual(len(delta["new"]), 1)
        self.assertEqual(delta["new"], delta["historical"])
        self.assertEqual(bad.read_bytes(), b"{}\ninvalid\ninvalid\n")
        report["tools"]["text"] = "2"
        self.assertEqual(assess(report, self.baseline, rule)["status"], "unknown")

    def test_mature_rule_blocks_even_if_baseline_replaced_or_incomplete(self):
        from verify_text_policy import Rule, gate, enforce

        evidence = dict(
            defect="x", bad="x", good="y", boundary="empty", review="checked", fix="LF", first_seconds=1, seconds=2
        )
        rule = Rule("text.final-newline", "text", "1", self.digest, stage="new", evidence=evidence)
        report = self.scan()
        for key in ("tools", "issues", "coverage", "complete"):
            self.assertEqual(gate({k: v for k, v in report.items() if k != key}, self.baseline, [rule])["exit_code"], 1)
        self.source.write_bytes(b"new")
        replacement = self.scan()
        protected = self.root / "docs/verify/text-baseline.json"
        protected.parent.mkdir(parents=True)
        protected.write_bytes(self.baseline.read_bytes())
        self.assertEqual(enforce(self.root, [rule])["exit_code"], 1)
        self.source.write_bytes(b"old")
        self.assertEqual(enforce(self.root, [rule])["exit_code"], 0)
        self.assertEqual(protected.read_bytes(), self.baseline.read_bytes())
        self.assertEqual(gate(replacement, self.baseline, [rule])["exit_code"], 1)
        for data in (json.dumps(replacement).encode(), b"{", None):
            if data:
                self.baseline.write_bytes(data)
            else:
                self.baseline.unlink()
            result = gate(replacement, self.baseline, [rule])
            self.assertEqual(result["exit_code"], 1)
            self.assertEqual(result["decisions"][0]["status"], "unknown")
            self.assertIn("恢复", result["decisions"][0]["recovery"])
        self.assertEqual(
            gate(replacement, self.baseline, [Rule("text.final-newline", "text", "1", self.digest)])["exit_code"], 0
        )

    def test_runtime_rule_keeps_running_without_the_ruff_trial(self):
        from verify_text_policy import Rule, enforce

        src = self.root / "ae.py"
        src.write_bytes(b"import os\n")
        self.git("add", "ae.py")
        baseline = self.root / "docs/verify/text-baseline-python.json"
        baseline.parent.mkdir(parents=True)
        baseline.write_bytes(json.dumps(verify_text.scan(self.root, only_tools={"text"})).encode())
        rule = Rule(
            "python.stdlib",
            "text",
            "1",
            hashlib.sha256(baseline.read_bytes()).hexdigest(),
            stage="full",
            kind="python",
            inventory=baseline.name,
            evidence=dict(
                defect="nonstdlib",
                bad="external",
                good="os",
                boundary="local",
                review="checked",
                fix="stdlib",
                first_seconds=1,
                seconds=2,
            ),
        )
        self.assertEqual(enforce(self.root, [rule])["exit_code"], 0)
        src.write_bytes(b"import synthetic_external_package\n")
        self.assertEqual(enforce(self.root, [rule])["exit_code"], 1)


class EnabledTextRulesTests(unittest.TestCase):
    def test_promoted_rules_on_the_checked_out_tree(self):
        from verify_text_policy import enforce

        result = enforce(Path(__file__).resolve().parents[1])
        self.assertEqual(result["exit_code"], 0, json.dumps(result, ensure_ascii=False))
